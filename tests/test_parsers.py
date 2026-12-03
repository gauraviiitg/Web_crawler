from datetime import datetime
from pathlib import Path

import pytest

from crawler.analyse import (
    _validate, analyse_tenders, match_sections, parse_llm_json, rule_analysis, section_matchers,
)
from crawler.briefing import build_briefing
from crawler.districts import STATEWIDE, districts_for
from crawler.gepnic import (
    TENDER_ID_RE, ListingRow, SessionExpired, parse_amount, parse_date, parse_detail,
    parse_org_list, parse_org_tenders,
)
from crawler.store import Store, family_key

FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-10-27T09:00"


def read(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_helpers():
    assert parse_date("13-Oct-2026 03:00 PM") == "2026-10-13T15:00"
    assert parse_date("NA") is None
    assert parse_amount("15,00,000") == 1500000
    assert parse_amount("NA") is None
    assert family_key("2026_CEPWD_604884_4") == "2026_CEPWD_604884"
    assert TENDER_ID_RE.search("[TN-2206][2026_JdVVN_603006_1]").group(0) == "2026_JdVVN_603006_1"


def test_org_list():
    orgs = parse_org_list(read("org_list.html"))
    assert len(orgs) == 90
    assert sum(o.count for o in orgs) == 2149
    assert all("DirectLink" in o.link for o in orgs)


def test_org_tenders_all_rows_on_one_page():
    rows = parse_org_tenders(read("org_tenders.html"), "PWD - CE AND AS")
    assert len(rows) == 720
    assert len({r.tender_id for r in rows}) == 720
    first = rows[0]
    assert first.tender_id == "2026_CEPWD_604884_4"
    assert first.title and not first.title.startswith("[")
    assert first.closing and first.published and first.opening
    assert "FrontEndViewTender" in first.link


def test_detail():
    d = parse_detail(read("tender_detail.html"))
    assert d["tender_id"] == "2026_AGRIC_603900_1"
    assert d["ref_no"] == "ENIT 02/2026-27/3746-47 Chittorgarh"
    assert d["tender_value"] == 1500000
    assert d["emd"] == 30000
    assert d["tender_fee"] == 1000
    assert d["tender_category"] == "Goods"
    assert d["location"] == "Chittorgarh"
    assert d["pincode"] == "312001"
    assert d["bid_end"] == "2026-10-28T11:00"
    assert "Tendernotice_1.pdf" in d["nit_documents"]
    assert "BOQ_1071057.xls" in d["work_documents"]


def test_detail_rejects_non_detail_page():
    with pytest.raises(SessionExpired):
        parse_detail(read("org_list.html"))


def row(**kw):
    base = dict(tender_id="2026_TEST_1_1", title="Road work Jaipur", ref_no="NIT 1",
                org_chain="PWD", published="2026-10-20T10:00", closing="2026-11-05T18:00",
                opening="2026-11-06T11:00", link="x", organisation="PWD")
    base.update(kw)
    return ListingRow(**base)


def test_dedup_lifecycle(tmp_path):
    store = Store(tmp_path / "t.json")
    r = row()
    detail = {"tender_id": r.tender_id, "title": r.title, "tender_value": 100000.0, "bid_end": r.closing}
    assert store.classify(r) == "new"
    assert store.upsert(r, detail, NOW) == "new"
    store.save()

    store = Store(tmp_path / "t.json")
    assert store.classify(r) == "unchanged"

    moved = row(closing="2026-11-10T18:00")
    assert store.classify(moved) == "changed"
    assert store.upsert(moved, dict(detail, bid_end=moved.closing), "2026-10-28T09:00") == "updated"
    rec = store.tenders[r.tender_id]
    assert rec["changes"][-1]["fields"] == ["bid_end"]
    assert rec["first_seen"] == NOW

    retender = row(tender_id="2026_TEST_1_2")
    store.upsert(retender, dict(detail, tender_id="2026_TEST_1_2"), NOW)
    assert store.related_tenders("2026_TEST_1_2") == ["2026_TEST_1_1"]

    counts = store.mark_missing({"2026_TEST_1_2"}, "2026-11-11T09:00")
    assert counts == {"closed": 1, "removed": 0}


def test_rule_analysis_and_validation():
    record = {"tender_id": "2026_X_1_2", "title": "Laying pipeline for water supply in Jodhpur",
              "closing": "2026-10-28T10:00", "lots_in_group": 3,
              "detail": {"tender_category": "Works", "payment_mode": "Offline"}}
    profile = {"interests": ["water supply and pipelines"], "locations": ["Jodhpur"]}
    a = rule_analysis(record, profile, datetime(2026, 10, 27, 9))
    assert a["sector"] == "Water & Sanitation"
    assert a["source"] == "rules"
    assert "one lot of many" in a["risk_flags"]

    fenced = '```json\n{"results": [{"tender_id": "A", "decision": "skip"}]}\n```'
    assert parse_llm_json(fenced) == [{"tender_id": "A", "decision": "skip"}]

    v = _validate({"decision": "Worth Reading", "relevance": "180", "sector": "Bogus"}, datetime(2026, 10, 27), "m")
    assert v["decision"] == "worth_reading" and v["relevance"] == 100 and v["sector"] == "Other"
    assert v["upfront_cost_inr"] is None and v["blockers"] == []


def test_new_company_feasibility():
    now = datetime(2026, 10, 27, 9)
    profile = {"experience_years": 0, "min_days_left": 5, "max_value_inr": 2500000,
               "interests": ["stationery"], "locations": ["Jaipur"]}
    goods = {"tender_category": "Goods", "tenderer_class": "ALL", "tender_value": 1800000,
             "emd": 36000, "emd_percentage": "2.00", "emd_exemption": "Yes", "tender_fee": 590,
             "processing_fee": 500, "fee_exemption": "No", "location": "Jaipur"}
    stationery = {"tender_id": "2026_DLB_1_1", "title": "Rate contract for stationery items",
                  "closing": "2026-11-02T13:00", "detail": goods}
    a = rule_analysis(stationery, profile, now)
    assert a["decision"] == "worth_reading" and a["blockers"] == []
    assert a["upfront_cost_inr"] == 795

    works = dict(stationery, detail=dict(goods, tender_category="Works", tenderer_class="Class C"))
    a = rule_analysis(works, profile, now)
    assert a["decision"] == "skip" and len(a["blockers"]) == 2

    drugs = dict(stationery, title="Supply of drugs and medicines")
    assert rule_analysis(drugs, profile, now)["decision"] == "skip"
    assert rule_analysis(works, profile, now)["reason_hi"].startswith("अभी संभव नहीं")


def test_personalised_sections():
    sections = [{"id": "photocopy", "name_en": "Photocopy & printing", "name_hi": "फोटोकॉपी",
                 "keywords": ["photostat", "photostate", "printer", "photo copy", "flex", "lamination"]}]
    m = section_matchers(sections)

    def rec(title, **detail):
        return {"tender_id": "2026_X_1_1", "title": title, "status": "active", "closing": "2026-11-05T18:00",
                "detail": detail}

    assert match_sections(rec("PHOTOSTATE WORK AT POLICE COMMISSIONERATE JAIPUR"), m) == ["photocopy"]
    assert match_sections(rec("Supply of printers"), m) == ["photocopy"]
    assert match_sections(rec("Photo  copy job work"), m) == ["photocopy"]
    assert match_sections(rec("Flexible pipe for water supply"), m) == []
    assert match_sections(rec("HDPE laminated kraft paper bag"), m) == []
    assert match_sections(rec("Annual contract", product_category="Photostat services"), m) == ["photocopy"]

    vehicles = section_matchers([{"id": "vehicles", "name_en": "Vehicle on hire", "keywords": [
        r"re:hir(?:e|ed|ing)\b.{0,40}?\b(?:vehicles?|cars?|tractors?|jcb)",
        r"re:(?:vehicles?|cars?|tankers?)\b.{0,25}?\b(?:on|for)\s+(?:hire|rent)", "innova"]}])
    assert match_sections(rec("Hiring of 2 nos. vehicles for the office"), vehicles) == ["vehicles"]
    assert match_sections(rec("Supply of water tanker on rent basis"), vehicles) == ["vehicles"]
    assert match_sections(rec("Garage cars", description="innova crysta on rent"), vehicles) == ["vehicles"]
    assert match_sections(rec("Maintenance of parks", sub_category="Water Tanker"), vehicles) == []
    assert match_sections(rec("Supply of vehicle tyres"), vehicles) == []

    tenders = {"2026_X_1_1": rec("Photostat work", tender_category="Services", tenderer_class="ALL")}
    cfg = {"profile": {"experience_years": 0}, "llm": {"providers": []}, "personalised": sections}
    stats = analyse_tenders(tenders, cfg, datetime(2026, 10, 27, 9))
    assert tenders["2026_X_1_1"]["personal"] == ["photocopy"]
    assert stats["personalised"] == {"photocopy": 1}
    assert "personalised: Photocopy & printing" in tenders["2026_X_1_1"]["analysis"]["reason"]


NEWCO = {"experience_years": 0, "min_days_left": 5, "max_value_inr": 2500000, "max_upfront_inr": 10000,
         "interests": ["stationery"], "locations": ["Jaipur"]}
GEM_DOC = {
    "b_id": [9993190], "b_bid_number": ["GEM/2026/B/8123892"], "b_category_name": ["Photo Copy Paper A4"],
    "b_total_quantity": [17], "b_status": [1], "b_bid_type": [1], "is_rc_bid": [0],
    "ba_is_limited_tendering": [0], "ba_is_global_tendering": [0],
    "final_start_date_sort": ["2026-10-06T17:21:23Z"], "final_end_date_sort": ["2026-11-20T21:00:00Z"],
    "ba_official_details_minName": ["Ministry of Railways"], "ba_official_details_deptName": ["North Western Railway"],
}


def test_gem_row_and_source_separation(tmp_path):
    from crawler.gem import to_row

    row, detail = to_row(GEM_DOC, ["Jaipur"])
    assert row.tender_id == "GEM/2026/B/8123892" and row.source == "gem"
    assert row.closing == "2026-11-20T21:00" and row.organisation == "North Western Railway"
    assert detail["pdf_url"].endswith("/showbidDocument/9993190") and detail["tender_category"] == "Goods"

    store = Store(tmp_path / "t.json")
    now = "2026-10-27T20:00"
    assert store.upsert(row, detail, now) == "new"
    assert store.tenders[row.tender_id]["family"] == row.tender_id
    store.mark_missing(set(), now)  # an eProc crawl must not close GeM bids
    assert store.tenders[row.tender_id]["status"] == "active"
    store.mark_missing(set(), now, source="gem")
    assert store.tenders[row.tender_id]["status"] == "removed"

    record = {**store.tenders[row.tender_id], "status": "active"}
    assert districts_for(record) == ["Jaipur"]
    a = rule_analysis(record, NEWCO, datetime(2026, 10, 27, 20, 0))
    assert a["upfront_cost_inr"] == 0 and not a["blockers"]
    limited, ldetail = to_row({**GEM_DOC, "ba_is_limited_tendering": [1]}, [])
    assert rule_analysis({**record, "detail": ldetail}, NEWCO, datetime(2026, 10, 27))["blockers"]


def test_gem_snapshot_roundtrip(tmp_path):
    from crawler.gem import load_snapshot, save_snapshot

    path = tmp_path / "gem.json"
    save_snapshot(path, [({**GEM_DOC, "extra": [1]}, ["Jaipur"])], {"listed": 1, "complete": True}, "2026-10-27T08:00")
    bids, stats = load_snapshot(path, datetime(2026, 10, 27, 9), 36)
    assert bids[0][1] == ["Jaipur"] and "extra" not in bids[0][0] and stats["fetched_at"] == "2026-10-27T08:00"
    assert load_snapshot(path, datetime(2026, 10, 29, 9), 36) is None


def test_done_today(tmp_path):
    import json

    from crawler.main import done_today

    data, snap = tmp_path / "t.json", tmp_path / "g.json"
    now = datetime(2026, 10, 28, 4, 0)
    assert not done_today("eproc", data, snap, now) and not done_today("gem", data, snap, now)
    runs = [{"started": "2026-10-28T03:02", "status": "crawl_failed", "crawl": None},
            {"started": "2026-10-27T03:02", "status": "ok", "crawl": {"complete": True}}]
    data.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert not done_today("eproc", data, snap, now)
    runs.append({"started": "2026-10-28T04:01", "status": "ok", "crawl": {"complete": True}})
    data.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert done_today("eproc", data, snap, now)
    snap.write_text(json.dumps({"fetched_at": "2026-10-28T03:05", "stats": {"complete": True}}), encoding="utf-8")
    assert done_today("gem", data, snap, now)


def test_shpp_tables_corrigenda_and_cancellations(tmp_path):
    from crawler.main import merge_shpp
    from crawler.shpp import ShppClient, pager_links, parse_date as shpp_date, parse_tables

    home = read("shpp_home.html")
    rows = parse_tables(home)
    assert len(rows) == 5 and rows[0]["ubn"] == "Services/2026-27/0143/058"
    assert rows[1]["location"] == "Dy. Director, Women & Child Development Deptt., Dholpur"
    base = "https://shpp.rajasthan.gov.in/"
    assert pager_links(home, base) == ["https://shpp.rajasthan.gov.in/bids/latest?page=1"]
    assert shpp_date("16-12-2026", end_of_day=True) == "2026-12-16T23:59" and shpp_date("-") is None

    client = ShppClient(base_url="https://shpp.rajasthan.gov.in", delay=0)
    pages = {base: home, base + "bids/latest?page=1": read("shpp_more.html")}
    client._get = lambda url: pages[url] if url in pages else (_ for _ in ()).throw(RuntimeError("404"))
    rows, stats = client.rows()
    assert stats["pages"] == 2 and stats["page_errors"] == 1 and len(rows) == 6

    store = Store(tmp_path / "t.json")
    store.upsert(ListingRow("Works/2026-27/0022/064", "Leakage", "", "PHED", None, "2026-12-14T23:59", None,
                            "", source="shpp"), {"title": "Leakage"}, NOW)
    stats = merge_shpp(rows, stats, store, "2026-12-03T03:00", base)
    assert stats["listed"] == 4 and stats["cancelled"] == 1 and stats["new"] == 3
    bags = store.tenders["Goods/2026-27/0095/012"]
    assert bags["source"] == "shpp" and bags["closing"] == "2026-12-20T23:59"
    assert bags["detail"]["corrigendum"] == "Goods/2026-27/0095/012-Cor-0279"
    assert bags["detail"]["tender_category"] == "Goods" and bags["organisation"] == "Women Empowerment Department, Jaipur"
    assert districts_for(bags) == ["Dholpur"]
    assert store.tenders["Works/2026-27/0022/064"]["status"] == "removed"
    assert store.tenders["Goods/2026-27/0017/007"]["closing"] is None
    assert family_key("Goods/2026-27/0095/012") == "Goods/2026-27/0095/012"
    analysis = rule_analysis(bags, NEWCO, datetime(2026, 12, 3, 3))
    assert any("SHPP" in f for f in analysis["risk_flags"])


def test_shpp_snapshot_and_done_today(tmp_path):
    import json

    from crawler.main import done_today
    from crawler.shpp import load_snapshot, parse_tables, save_snapshot

    path = tmp_path / "shpp.json"
    save_snapshot(path, parse_tables(read("shpp_home.html")), {"pages": 1}, "2026-12-03T03:05")
    rows, stats = load_snapshot(path, datetime(2026, 12, 3, 9), 36)
    assert len(rows) == 5 and stats["from_snapshot"] and stats["fetched_at"] == "2026-12-03T03:05"
    assert load_snapshot(path, datetime(2026, 12, 5, 9), 36) is None

    data, now = tmp_path / "t.json", datetime(2026, 12, 3, 4)
    runs = [{"started": "2026-12-03T03:00", "status": "crawl_failed", "shpp": {"error": "timeout"}}]
    data.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert not done_today("shpp", data, path, now)
    runs.append({"started": "2026-12-03T03:40", "status": "ok", "shpp": {"listed": 4, "fetched_at": "2026-12-02T03:05"}})
    data.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert not done_today("shpp", data, path, now)
    runs.append({"started": "2026-12-03T03:50", "status": "ok", "shpp": {"listed": 4}})
    data.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert done_today("shpp", data, path, now)


def test_districts():
    assert districts_for({"location": "ADA, Ajmer"}) == ["Ajmer"]
    assert districts_for({"location": "Dholpur and Bharatpur"}) == ["Bharatpur", "Dholpur"]
    assert districts_for({"location": "Nathdwara"}) == ["Rajsamand"]
    assert districts_for({"location": "Nagar Palika Mundawar", "detail": {"pincode": "301407"}}) == ["Alwar"]
    assert districts_for({"location": "All Rajasthan"}) == [STATEWIDE]
    assert districts_for({"location": "as per NIT", "org_chain": "PHED, Jaipur||ACE (Proj.) Bharathpur"}) == ["Bharatpur"]


def test_briefing_template_without_llm():
    now = datetime(2026, 10, 27, 9)
    cfg = {"profile": {"experience_years": 0, "min_days_left": 5, "interests": ["stationery"],
                       "locations": ["Jaipur"], "base_location": "Jaipur"},
           "llm": {"providers": []}, "briefing": {"top_picks": 2}}
    detail = {"tender_category": "Goods", "tenderer_class": "ALL", "tender_value": 1800000, "emd": 36000,
              "emd_exemption": "Yes", "tender_fee": 590, "processing_fee": 500, "location": "Jaipur",
              "payment_mode": "Offline"}
    tenders = {}
    for i, title in enumerate(["Rate contract for stationery", "Supply of canvas bags", "Construction of road"]):
        rec = {"tender_id": f"2026_X_{i}_1", "title": title, "status": "active", "closing": "2026-11-02T13:00",
               "first_seen": "2026-10-27T09:00", "detail": detail}
        rec["analysis"] = rule_analysis(rec, cfg["profile"], now)
        tenders[rec["tender_id"]] = rec
    b = build_briefing(tenders, cfg, now)
    assert b["source"] == "template" and b["candidates"] == 2
    assert [p["tender_id"] for p in b["picks"]] == ["2026_X_0_1", "2026_X_1_1"]
    assert b["picks"][0]["is_new"] and b["headline_hi"] and b["picks"][1]["risks_hi"]
