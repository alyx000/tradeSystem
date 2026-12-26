"""正式复核事后对照。历史联调不计。早盘取意见生成后首个指定槽。"""

from services.course_0408_monitor import comparison

from .test_course_0408_monitor_facts import A, D, T, at


def book(when="09:44", mode="morning", verdict="成立"):
    day = T if mode == "close" else D
    return {
        "date": day,
        "mode": mode,
        "finished_at": at(when, day).isoformat(),
        "rows": [
            {
                "kind": "volume" if mode == "close" else "weak",
                "signal_date": T,
                "items": [{"id": 1, "code": A, "name": "甲"}],
                "opinions": [{"id": 1, "verdict": verdict}],
            }
        ],
    }


def archive():
    return {
        "trade_date": D,
        "report": {
            "sessions": [{"day": D, "signal_day": T, "source": "live"}],
            "events": [
                {
                    "signal_date": T,
                    "code": A,
                    "name": "甲",
                    "mode": k,
                    "source": "live",
                    "outcomes": {"1": {"status": "complete", "date": D, "ret": 10, "after": 8, "price": 11}},
                }
                for k in ("volume", "weak")
            ],
        },
    }


def test_review_feedback_drops_samples_and_uses_price_after_review(tmp_path, monkeypatch):
    monkeypatch.setattr(
        comparison, "_later_quotes", lambda *a: {A: {"price": 10.5, "quote_at": at("09:52").isoformat()}}
    )
    books = [book(mode="sample"), book(mode="close", when="22:55"), book()]
    rows = comparison.compare(tmp_path, archive(), books)
    assert len(rows) == 2
    full = next(r for r in rows if r["kind"] == "volume")
    assert full["median"] == 10 and full["known"] == full["positive"] == 1
    morning = next(r for r in rows if r["kind"] == "weak")
    assert morning["median"] == 4.7619 and morning["known"] == morning["total"] == 1


def test_no_reconstruction_or_lookahead_and_no_imputation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        comparison, "_later_quotes", lambda *a: {A: {"price": 10.5, "quote_at": at("09:52").isoformat()}}
    )
    missing = comparison.compare(tmp_path, archive(), [book("09:54")])[0]
    assert (
        missing["total"] == 1
        and missing["known"] == 0
        and missing["median"] is None
        and missing["positive"] is None
    )
    past = archive()
    past["report"]["sessions"][0]["source"] = "replay"
    assert not comparison.compare(tmp_path, past, [book()])
    event = archive()
    event["report"]["events"][-1]["outcomes"]["1"] = {"status": "missing_data"}
    assert comparison.compare(tmp_path, event, [book()])[0]["known"] == 0
    assert not comparison.compare(tmp_path, None, [book()])
