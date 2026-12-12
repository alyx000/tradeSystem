"""Read-only, local codec checks for the QQ archive intake."""
from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import shutil
import struct
import subprocess
import wave
from collections import Counter
from pathlib import Path


class MediaError(RuntimeError):
    def __init__(self, status: str, detail: str):
        super().__init__(detail)
        self.status = status


def require(condition, detail: str) -> None:
    if not condition:
        raise MediaError("validation_pending", detail)


def local_command(*argv: str, timeout: int = 240, environment: dict | None = None) -> bytes:
    env = dict(os.environ, LC_ALL="C", **(environment or {}))
    try:
        run = subprocess.run(argv, capture_output=True, timeout=timeout, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaError("tool_failed", f"{Path(argv[0]).name}: {exc}") from exc
    if run.returncode != 0 or run.stderr.strip():
        detail = (run.stderr or run.stdout)[-900:].decode("utf-8", "replace").strip()
        raise MediaError("tool_failed", f"{Path(argv[0]).name} exit {run.returncode}: {detail}")
    return run.stdout


def pcm_wave(path: Path, *, frames: int | None = None, rate: int | None = None, channels: int | None = None) -> dict:
    with path.open("rb") as raw:
        head = raw.read(12)
        require(len(head) == 12 and head[:4] == b"RIFF" and head[8:] == b"WAVE", "invalid RIFF/WAVE header")
        end = 8 + struct.unpack_from("<I", head, 4)[0]
        require(end == os.fstat(raw.fileno()).st_size, "RIFF length differs from the physical file")
        data_sizes = []
        while raw.tell() < end:
            header = raw.read(8)
            require(len(header) == 8, "truncated RIFF chunk header")
            chunk_type, size = struct.unpack("<4sI", header)
            stop = raw.tell() + size + (size & 1)
            require(stop <= end, "truncated RIFF chunk")
            if chunk_type == b"data":
                data_sizes.append(size)
            raw.seek(stop)
        require(len(data_sizes) == 1 and data_sizes[0] > 0, "missing or repeated RIFF data chunk")
    digest = hashlib.sha256()
    size = 0
    with wave.open(str(path), "rb") as stream:
        n, hz, ch, width = stream.getnframes(), stream.getframerate(), stream.getnchannels(), stream.getsampwidth()
        require(n > 0 and hz > 0 and ch > 0 and width > 0, "empty or invalid PCM")
        require(stream.getcomptype() == "NONE", "WAVE output is not PCM")
        require(frames in (None, n) and rate in (None, hz) and channels in (None, ch), "PCM coverage or parameters differ")
        while data := stream.readframes(65536):
            digest.update(data)
            size += len(data)
        require(stream.tell() == n and size == data_sizes[0] == n * ch * width, "truncated or incomplete PCM")
        return dict(pcm_frames=n, sample_rate=hz, channels=ch, pcm_bits=width * 8,
                    pcm_bytes=size, pcm_sha256=digest.hexdigest(), pcm_read_eof=True)


def afinfo(path: Path) -> dict:
    output = local_command("/usr/bin/afinfo", "-r", str(path)).decode("utf-8", "replace")
    fmt = re.search(r"Data format:\s+(\d+) ch,\s+(\d+) Hz,\s+(\S+).*?,\s*(\d+) frames/packet", output)
    fields = {
        "file_type": r"File type ID:\s*(\S+)", "tracks": r"Num Tracks:\s*(\d+)",
        "packets": r"audio packets:\s*(\d+)", "compressed_bytes": r"audio bytes:\s*(\d+)",
        "data_offset": r"audio data file offset:\s*(\d+)",
    }
    matches = {key: re.search(pattern, output) for key, pattern in fields.items()}
    if not fmt or not all(matches.values()):
        raise MediaError("tool_failed", "afinfo did not provide a complete packet/track report")
    ch, hz, codec, frame = fmt.groups()
    trim = re.search(r"audio (\d+) valid frames \+ (\d+) priming \+ (\d+) remainder = (\d+)", output)
    info = {key: m[1] if key == "file_type" else int(m[1]) for key, m in matches.items()}
    expected = info["packets"] * int(frame)
    require(info["tracks"] == 1 and expected > 0, "Core Audio coverage unavailable for all tracks")
    if trim:
        valid, priming, remainder, full = map(int, trim.groups())
        require(full == expected == valid + priming + remainder and valid > 0, "inconsistent gapless packet table")
        info["gapless_trim"] = dict(priming=priming, remainder=remainder)
    else:
        valid = expected
        info["gapless_trim"] = None
    return dict(info, codec=codec, rate=int(hz), channels=int(ch), frames_per_packet=int(frame),
                full_packet_samples=expected, decoded_frames=valid)


def decode_native(path: Path, work: Path, info: dict) -> dict:
    pcm = work / "pcm.wav"
    local_command("/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16", str(path), str(pcm))
    return dict(pcm_wave(pcm, frames=info["decoded_frames"], rate=info["rate"], channels=info["channels"]),
                decoder="macOS afconvert WAVE LEI16")


def mp3_frame(header: int) -> tuple[int, int, int, int]:
    version, layer = header >> 19 & 3, header >> 17 & 3
    bitrate_index, clock = header >> 12 & 15, header >> 10 & 3
    require(header >> 21 == 0x7FF and version in (3, 2, 0) and layer == 1
            and 0 < bitrate_index < 15 and clock < 3, "invalid or unsupported Layer III frame")
    rates = (44100, 48000, 32000)
    kbps = ((0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320) if version == 3 else
            (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160))[bitrate_index]
    hz = rates[clock] // {3: 1, 2: 2, 0: 4}[version]
    frame = (144000 if version == 3 else 72000) * kbps // hz + (header >> 9 & 1)
    return frame, hz, 1 if (header >> 6 & 3) == 3 else 2, 1152 if version == 3 else 576


def inspect_mp3(path: Path, work: Path) -> dict:
    info = afinfo(path)
    require(info["file_type"] == "MPG3" and info["codec"] == ".mp3", "Core Audio did not confirm MPEG Layer III")
    digest = hashlib.sha256()
    start, count = info["data_offset"], 0
    end = start + info["compressed_bytes"]
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        require(0 <= start < end <= len(raw), "MP3 packet extent outside source")
        require(start == 0 or raw[:3] == b"ID3", "unrecognized MP3 prefix")
        tail = len(raw) - end
        require(tail == 0 or (tail == 128 and raw[end:end + 3] == b"TAG"), "unrecognized bytes after MP3 frames")
        pos = start
        while pos < end:
            require(pos + 4 <= end, "short MP3 header")
            length, hz, ch, samples = mp3_frame(struct.unpack_from(">I", raw, pos)[0])
            require(length >= 4 and pos + length <= end, "truncated MP3 frame")
            require((hz, ch, samples) == (info["rate"], info["channels"], info["frames_per_packet"]),
                    "MP3 frame and probe parameters differ")
            digest.update(raw[pos:pos + length])
            pos += length
            count += 1
    require(count == info["packets"], "MP3 frame count differs from probe")
    return dict(format="MP3", container="MPEG audio elementary stream", codec="MPEG Audio Layer III",
                audio_tracks=1, video_tracks=0, packets=count, compressed_bytes=info["compressed_bytes"],
                packet_data_sha256=digest.hexdigest(), audio_offset=start, trailing_id3v1_bytes=tail,
                full_packet_samples=info["full_packet_samples"], gapless_trim=info["gapless_trim"],
                gapless_note="Null means the decoder did not report trimming, not that the source has no marker.",
                **decode_native(path, work, info))


def mp4_boxes(raw, first, last):
    while first < last:
        require(first + 8 <= last, "truncated MP4 atom")
        length, tag = struct.unpack_from(">I4s", raw, first)
        header = 8
        if length == 1:
            require(first + 16 <= last, "truncated extended MP4 atom")
            length, header = struct.unpack_from(">Q", raw, first + 8)[0], 16
        elif length == 0:
            length = last - first
        require(header <= length <= last - first, "MP4 atom outside parent")
        yield tag, first + header, first + length
        first += length


def mp4_index(path: Path) -> list[dict]:
    tracks, used = [], []
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        top = list(mp4_boxes(raw, 0, len(raw)))
        require(top and top[0][0] == b"ftyp" and not any(tag == b"moof" for tag, _, _ in top),
                "fragmented or unsupported MP4 layout")
        mdat = [(start, end) for tag, start, end in top if tag == b"mdat"]

        def one(atoms, *kinds):
            matches = [(start, end) for tag, start, end in atoms if tag in kinds]
            require(len(matches) == 1, f"expected exactly one MP4 atom {kinds}")
            return matches[0]

        def children(atoms, kind):
            return list(mp4_boxes(raw, *one(atoms, kind)))

        def table(atoms, kinds, fmt):
            start, end = one(atoms, *kinds)
            require(start + 8 <= end, f"short MP4 table {kinds}")
            count = struct.unpack_from(">I", raw, start + 4)[0]
            require(count > 0 and start + 8 + struct.calcsize(fmt) * count == end, f"invalid MP4 table {kinds}")
            return struct.iter_unpack(fmt, raw[start + 8:end])

        for tag, start, end in children(top, b"moov"):
            if tag != b"trak":
                continue
            trak = list(mp4_boxes(raw, start, end))
            mdia = children(trak, b"mdia")
            h, h_end = one(mdia, b"hdlr")
            require(h + 12 <= h_end and raw[h + 8:h + 12] in (b"soun", b"vide"), "unsupported MP4 track handler")
            kind = {"soun": "audio", "vide": "video"}[raw[h + 8:h + 12].decode("ascii")]
            tk, tk_end = one(trak, b"tkhd")
            md, md_end = one(mdia, b"mdhd")

            def header_value(pos, stop):
                require(pos < stop and raw[pos] in (0, 1), "unsupported MP4 header version")
                offset = pos + (12 if raw[pos] == 0 else 20)
                require(offset + 4 <= stop, "short MP4 track or media header")
                return struct.unpack_from(">I", raw, offset)[0]

            tid, scale = header_value(tk, tk_end), header_value(md, md_end)
            require(tid > 0 and scale > 0 and not any(t["track_id"] == tid for t in tracks),
                    "invalid or repeated MP4 track ID/timebase")
            stbl = children(children(mdia, b"minf"), b"stbl")
            desc, desc_end = one(stbl, b"stsd")
            require(desc + 8 <= desc_end and struct.unpack_from(">I", raw, desc + 4)[0] == 1,
                    "unsupported MP4 sample descriptions")
            formats = list(mp4_boxes(raw, desc + 8, desc_end))
            require(len(formats) == 1, "invalid MP4 sample entry")
            codec_tag = formats[0][0].decode("ascii", "replace")
            sz, sz_end = one(stbl, b"stsz")
            require(sz + 12 <= sz_end, "short MP4 sample size table")
            uniform, count = struct.unpack_from(">II", raw, sz + 4)
            require(count > 0 and count <= len(raw) and sz_end - sz == 12 + (0 if uniform else count * 4),
                    "inconsistent MP4 sample count")
            sizes = None if uniform else struct.iter_unpack(">I", raw[sz + 12:sz_end])
            timing = list(table(stbl, (b"stts",), ">II"))
            require(all(n > 0 and d > 0 for n, d in timing) and sum(n for n, _ in timing) == count,
                    "MP4 timing does not cover all samples")
            offset_kind = b"co64" if any(tag == b"co64" for tag, _, _ in stbl) else b"stco"
            one(stbl, b"co64", b"stco")
            offsets = list(table(stbl, (offset_kind,), ">Q" if offset_kind == b"co64" else ">I"))
            rules = list(table(stbl, (b"stsc",), ">III"))
            require(rules[0][0] == 1 and all(1 <= c <= len(offsets) and n > 0 and d == 1 for c, n, d in rules)
                    and all(a[0] < b[0] for a, b in zip(rules, rules[1:])), "invalid MP4 chunk rules")
            samples, total, rule = 0, 0, 0
            packet_hash = hashlib.sha256()
            for i, (pos,) in enumerate(offsets, 1):
                if rule + 1 < len(rules) and rules[rule + 1][0] == i:
                    rule += 1
                n = rules[rule][1]
                require(samples + n <= count, "MP4 chunks name too many samples")
                size = n * uniform
                if sizes is not None:
                    for _ in range(n):
                        (packet_size,) = next(sizes)
                        require(packet_size > 0, "empty MP4 sample")
                        size += packet_size
                stop = pos + size
                require(any(a <= pos < stop <= b for a, b in mdat), "MP4 sample outside mdat")
                used.append((pos, stop))
                for chunk in range(pos, stop, 1024 * 1024):
                    packet_hash.update(raw[chunk:min(stop, chunk + 1024 * 1024)])
                total += size
                samples += n
            require(samples == count, "MP4 chunks do not cover all samples")
            tracks.append(dict(track_id=tid, kind=kind, codec_tag=codec_tag, packets=count,
                               compressed_bytes=total, packet_data_sha256=packet_hash.hexdigest(),
                               data_offset=min(c for c, in offsets), mdat_chunks=len(offsets),
                               time_scale=scale, duration_ticks=sum(n * d for n, d in timing)))
    used.sort()
    require(tracks and all(a[1] <= b[0] for a, b in zip(used, used[1:])), "empty or overlapping MP4 data ranges")
    return tracks


def decode_mp4_ffmpeg(path: Path, work: Path, tracks: list[dict]) -> None:
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise MediaError("tool_failed", "MP4 tracks need a compatible local decoder; ffmpeg/ffprobe not available")
    probe = ("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov")
    streams = json.loads(local_command(*probe, "-count_packets", "-show_streams", "-of", "json", str(path)))["streams"]
    frames = json.loads(local_command(*probe, "-show_frames", "-show_entries", "frame=stream_index,nb_samples",
                                      "-of", "json", str(path)))["frames"]
    counts, samples = Counter(), Counter()
    for frame in frames:
        counts[frame["stream_index"]] += 1
        samples[frame["stream_index"]] += int(frame.get("nb_samples", 0))
    by_id = {int(s["id"], 0): s for s in streams}
    require(len(streams) == len(tracks) == len(by_id), "probe omitted or duplicated MP4 tracks")
    for track in tracks:
        stream = by_id.get(track["track_id"])
        require(stream and stream["codec_type"] == track["kind"] and int(stream["nb_read_packets"]) == track["packets"],
                "probe track or packet count differs from MP4 sample table")
        idx = stream["index"]
        args = ("ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                "-f", "mov", "-i", str(path), "-map", f"0:{idx}")
        track.update(codec=stream["codec_name"], decoder="FFmpeg")
        if track["kind"] == "audio":
            rate = int(stream["sample_rate"])
            require(rate > 0 and samples[idx] > 0 and samples[idx] * track["time_scale"] == track["duration_ticks"] * rate,
                    "decoded audio sample count does not cover the MP4 timebase; trimming requires independent proof")
            target = work / f"track-{idx}.wav"
            local_command(*args, "-c:a", "pcm_s16le", "-f", "wav", str(target))
            track.update(pcm_wave(target, frames=samples[idx], rate=rate, channels=stream["channels"]))
        else:
            require(counts[idx] == track["packets"], "decoded video frame count differs from MP4 sample count")
            target = work / f"track-{idx}.framehash"
            local_command(*args, "-fps_mode", "passthrough", "-f", "framehash", "-hash", "sha256", str(target))
            payload = target.read_bytes()
            rows = [line for line in payload.splitlines() if line and not line.startswith(b"#")]
            require(len(rows) == counts[idx] and all(re.search(rb",\s*[0-9a-f]{64}$", row) for row in rows),
                    "video framehash did not cover every frame")
            track.update(decoded_frames=len(rows), framehash_sha256=hashlib.sha256(payload).hexdigest())


def inspect_mp4(path: Path, work: Path) -> dict:
    tracks = mp4_index(path)
    audio = sum(t["kind"] == "audio" for t in tracks)
    video = len(tracks) - audio
    if len(tracks) == 1 and audio and tracks[0]["codec_tag"] == "mp4a":
        if path.suffix.lower() not in {".m4a", ".mp4"}:
            path = working_copy(path, work / "original-bytes.m4a")
        track = tracks[0]
        try:
            info = afinfo(path)
            if info["file_type"] not in {"m4af", "mp4f"} or info["codec"] != "aac":
                raise MediaError("tool_failed", "native AAC pathway does not support this track")
            require(all(info[k] == track[k] for k in ("data_offset", "packets", "compressed_bytes")),
                    "Core Audio packet range differs from MP4 sample table")
            require(track["time_scale"] == info["rate"]
                    and info["decoded_frames"] <= track["duration_ticks"] <= info["full_packet_samples"],
                    "MP4 timing differs from Core Audio coverage")
            track.update(codec="AAC", gapless_trim=info["gapless_trim"], **decode_native(path, work, info))
        except MediaError as exc:
            if exc.status != "tool_failed" or not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
                raise
            decode_mp4_ffmpeg(path, work, tracks)
            track["native_check_note"] = str(exc)
    else:
        decode_mp4_ffmpeg(path, work, tracks)
    return dict(format="MP4" if video else "M4A", container="ISO Base Media", audio_tracks=audio, video_tracks=video,
                packet_ranges_checked=True, tracks=tracks)


def working_copy(original: Path, target: Path) -> Path:
    shutil.copyfile(original, target)
    with original.open("rb") as a, target.open("rb") as b:
        require(hashlib.file_digest(a, "sha256").digest() == hashlib.file_digest(b, "sha256").digest(),
                "temporary original-byte copy differs")
    return target


def signature(head: bytes) -> str | None:
    if head.startswith(b"ID3") or (len(head) >= 4 and head[0] == 255 and head[1] & 224 == 224):
        return "mp3"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wave"
    return None


def inspect_av(path: Path, work: Path, head: bytes) -> dict:
    kind = signature(head)
    if kind == "mp3":
        target = path if path.suffix.lower() == ".mp3" else working_copy(path, work / "original-bytes.mp3")
        result = inspect_mp3(target, work)
        expected = {".mp3"}
    elif kind == "mp4":
        result = inspect_mp4(path, work)
        expected = {".mp4", ".m4v"} if result["video_tracks"] else {".m4a", ".mp4"}
    elif kind == "wave":
        result = dict(format="WAVE", container="RIFF", codec="PCM", audio_tracks=1, video_tracks=0, **pcm_wave(path))
        expected = {".wav", ".wave"}
    else:
        raise MediaError("validation_pending", "unrecognized media signature; no format was assumed from the suffix")
    return dict(result, original_extension=path.suffix, extension_mismatch=path.suffix.lower() not in expected)
