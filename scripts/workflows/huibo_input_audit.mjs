import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function pdfHash(file) {
  return createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

function matchesDriveTitle(row) {
  const title = row.title.replace(/^(.*)-(\d{6})$/, "20$2 $1").replace(/[/\\\r\n\t]/g, "_");
  const match = /^(.+) \[([a-f0-9]{16})\]\.pdf$/.exec(row.drive?.title || "");
  if (!match || match[1] !== title) return false;
  // 稳定全题跨日重上榜时，沿用已验证的首次归档 ID。
  return match[2] === row.report_id || (row.origin === "drive" && match[2] === row.original_report_id);
}

// 云端归档只在本轮专用临时目录中准备 Reader 输入。
export function driveStagingDirectory(date, directory) {
  if (!directory || !path.isAbsolute(directory)) throw new Error("drive_staging_directory_required");
  const resolved = fs.realpathSync(directory);
  const root = path.dirname(path.dirname(resolved));
  if (path.dirname(root) !== fs.realpathSync(os.tmpdir()) ||
      !/^huibo-drive-[a-zA-Z0-9_-]{6,}$/.test(path.basename(root)) ||
      resolved !== path.join(root, "downloaded", date) ||
      (fs.statSync(root).mode & 0o077) !== 0) {
    throw new Error("drive_staging_directory_mismatch");
  }
  return resolved;
}

// 独立审计负责 UI 标题、下载证据和 PDF 身份。正式任务在第一次派读前逐份核对实际输入。
export function openInputAudit({ date, invocationId, validationFile, archiveDir, allowPartial, driveFolderId, save }) {
  const result = {
    date, invocation_id: invocationId, workflow_input_audit_pass: false,
    expected_count: null, verified_input_count: 0, ordered_identity_match: false,
    rows: [], blocking_reasons: [],
  };

  function checked(action) {
    try {
      return action();
    } catch (error) {
      result.workflow_input_audit_pass = false;
      result.blocking_reasons = [error.message];
      save(result);
      throw error;
    }
  }

  const excluded = new Map();
  const rows = checked(() => {
    const receipt = JSON.parse(fs.readFileSync(validationFile, "utf8"));
    const rows = receipt.rows;
    if (receipt.date !== date || !Array.isArray(rows) || !rows.length || receipt.prescreened_count !== rows.length) {
      throw new Error("download_validation_incomplete");
    }
    const verified = rows.filter((row) => row?.status === "verified").length;
    const missing = rows.length - verified;
    if (!verified || receipt.verified_downloaded_count !== verified || receipt.missing_pdf_count !== missing ||
        receipt.download_validation_pass !== (missing === 0) || (missing > 0 && !allowPartial)) {
      throw new Error("download_validation_incomplete");
    }
    result.expected_count = verified;
    result.prescreened_count = rows.length;
    result.missing_pdf_count = missing;
    result.download_validation_pass = receipt.download_validation_pass;
    const ids = new Set();
    const hashes = new Set();
    const driveIds = new Set();
    if (Boolean(driveFolderId) !== (receipt.storage === "google_drive")) {
      throw new Error("download_validation_storage_mismatch");
    }
    if (path.basename(archiveDir) !== date || path.basename(path.dirname(archiveDir)) !== "downloaded") {
      throw new Error("download_validation_archive_directory_mismatch");
    }
    for (const row of rows) {
      if (!row || !row.title || !/^[a-f0-9]{16}$/.test(row.report_id) || ids.has(row.report_id)) {
        throw new Error("download_validation_invalid_or_duplicate_row");
      }
      ids.add(row.report_id);
      if (row.status !== "verified") {
        if (!row.reason) throw new Error("download_validation_missing_reason: " + row.report_id);
        excluded.set(row.report_id, row.reason);
        continue;
      }
      if (!/^[a-f0-9]{64}$/.test(row.sha256) || hashes.has(row.sha256)) {
        throw new Error("download_validation_invalid_or_duplicate_hash");
      }
      const archivedPdf = path.join(archiveDir, row.report_id + ".pdf");
      const recorded = row.archived_pdf || row.archive;
      if (!recorded || fs.realpathSync(recorded) !== fs.realpathSync(archivedPdf) ||
          !fs.lstatSync(archivedPdf).isFile() || pdfHash(archivedPdf) !== row.sha256) {
        throw new Error("audited_archive_mismatch: " + row.report_id);
      }
      if (driveFolderId) {
        const file = row.drive;
        if (!file?.id || !matchesDriveTitle(row) || driveIds.has(file.id) || file.shared !== false ||
            !Array.isArray(file.parent_ids) || !file.parent_ids.includes(driveFolderId) ||
            file.mime_type !== "application/pdf" || file.sha256_checksum !== row.sha256 ||
            Number(file.size) !== fs.statSync(archivedPdf).size ||
            !["terminal", "drive"].includes(row.origin)) {
          throw new Error("drive_archive_mismatch: " + row.report_id);
        }
        driveIds.add(file.id);
      }
      hashes.add(row.sha256);
    }
    return rows;
  });
  save(result);

  function checkCandidates(items) {
    checked(() => {
      result.ordered_identity_match = items.length === rows.length && rows.every((row, index) => {
        const candidate = items[index]?.candidate;
        return candidate?.report_id === row.report_id && candidate.title === row.title;
      });
      if (!result.ordered_identity_match) throw new Error("audited_candidate_order_or_title_changed");
    });
  }

  function prepareInputs(items, copyForReader) {
    checkCandidates(items);
    return checked(() => {
      const inputs = new Map();
      for (const [index, row] of rows.entries()) {
        if (excluded.has(row.report_id)) continue;
        const candidate = items[index].candidate;
        const archivedPdf = path.join(archiveDir, row.report_id + ".pdf");
        if (!candidate.pdf_path || fs.realpathSync(candidate.pdf_path) !== fs.realpathSync(archivedPdf)) {
          throw new Error("reader_archive_path_mismatch: " + row.report_id);
        }
        const readerPdf = copyForReader(candidate);
        const actual = pdfHash(readerPdf);
        if (actual !== row.sha256) throw new Error("reader_input_sha256_mismatch: " + row.report_id);
        inputs.set(row.report_id, readerPdf);
        result.rows.push({ report_id: row.report_id, title: row.title, archived_pdf: archivedPdf,
          llm_pdf_path: readerPdf, expected_sha256: row.sha256, sha256: actual, status: "verified",
          ...(driveFolderId ? {drive_file_id: row.drive.id, origin: row.origin} : {}) });
        result.verified_input_count = result.rows.length;
      }
      result.workflow_input_audit_pass = true;
      save(result);
      return inputs;
    });
  }
  function clearDriveInputs() {
    if (!driveFolderId) return;
    const removed = [];
    const retained = [];
    for (const row of rows) {
      if (row.status !== "verified") continue;
      const file = path.join(archiveDir, row.report_id + ".pdf");
      try {
        const stat = fs.lstatSync(file, {throwIfNoEntry: false});
        if (!stat) continue;
        if (fs.realpathSync(archiveDir) !== archiveDir || !stat.isFile() || pdfHash(file) !== row.sha256) {
          retained.push({report_id: row.report_id, reason: "drive_cleanup_file_changed"});
          continue;
        }
        fs.unlinkSync(file);
        removed.push(row.report_id);
      } catch (error) {
        retained.push({report_id: row.report_id, reason: error.code || "drive_cleanup_failed"});
      }
    }
    result.drive_staging_removed = removed;
    result.drive_staging_retained = retained;
    save(result);
    if (retained.length) throw new Error("drive_staging_cleanup_incomplete");
  }
  return { checkCandidates, prepareInputs, excluded, clearDriveInputs };
}
