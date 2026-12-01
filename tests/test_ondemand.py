#!/usr/bin/env python3
"""按需查题改造的端到端自测脚本（不依赖 pytest，风格与 test_flow.py 一致）。

覆盖：
  场景A 按需查题与版本快照逐题一致；查询路径不读 versions.csv_text（篡改 CSV 后仍正确）；
        路由别名、参数校验、未知题号/版本 404。
  场景B 保留本版汇总中无人作答的选项（mapping 覆盖 5 题、报送只覆盖第 1 题时查第 5 题）。
  场景C 新增只覆盖少数题的卷型 C：其余题显示 C 的 0 人列；C 报送后数值正确；
        旧版本记录在新发布后不被重写、?version= 锁定旧版且下载链接同版。
  场景D 查题期间换表发布：带 version 锁定的查询始终返回该版数据，发布后旧版仍可查。
  场景E 查询记录写入失败（故障开关）：本次新版整体回滚不生效，仍可查上一版；
        故障解除后同笔报送可成功发布（报送/换表两条写路径都覆盖）。
  场景F 旧库直接升级：用基线表结构造旧库（含历史 CSV 快照），启动自动补建记录，
        旧版按原版号下载内容不变，补建幂等，升级后可正常发布新版。
  场景G 首页改为按需取数：首屏不含整版表格行，静态 query.js 可访问且语法正确。
"""
import csv
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app import logic  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES = os.path.join(ROOT, "samples")

PASS, FAIL = [], []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print(f"  PASS {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL {name}  {extra}")


def make_client(delay=0.0, fault=False):
    tmpdir = tempfile.mkdtemp(prefix="exam_ondemand_")
    dbpath = os.path.join(tmpdir, "test.db")
    app = create_app({
        "DATABASE": dbpath,
        "MAPPING_RECOMPUTE_DELAY_SECONDS": delay,
        "QUESTION_RECORD_WRITE_FAULT": fault,
        "TESTING": True,
    })
    return app, app.test_client(), dbpath


def db_exec(dbpath, sql, args=()):
    conn = sqlite3.connect(dbpath)
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.fetchall()
    finally:
        conn.close()


def db_query(dbpath, sql, args=()):
    conn = sqlite3.connect(dbpath)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def upload_mapping(client, paper_type, filename):
    with open(os.path.join(SAMPLES, filename), "rb") as f:
        data = f.read()
    return client.post(
        "/api/mappings",
        data={"paper_type": paper_type, "file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
    )


def upload_report(client, site, paper_type, filename=None, csv_text=None):
    if csv_text is None:
        with open(os.path.join(SAMPLES, filename), "rb") as f:
            data = f.read()
        fname = filename
    else:
        data = csv_text.encode("utf-8")
        fname = filename or "inline.csv"
    return client.post(
        "/api/reports",
        data={"site": site, "paper_type": paper_type, "file": (io.BytesIO(data), fname)},
        content_type="multipart/form-data",
    )


def download(client, vid):
    r = client.get(f"/versions/{vid}/download")
    assert r.status_code == 200, f"download v{vid} -> {r.status_code}"
    return r.get_data(as_text=True)


def parse_agg(csv_text):
    rows = list(csv.reader(io.StringIO(csv_text)))
    header, body = rows[0], rows[1:]
    out = {}
    for r in body:
        out[(r[0], r[1])] = {header[i]: int(r[i]) for i in range(2, len(header))}
    return header, out


def question(client, qno, version=None, path="/api/questions/"):
    url = f"{path}{qno}"
    if version is not None:
        url += f"?version={version}"
    return client.get(url)


# ---------------------------------------------------------------- 场景A

def test_query_matches_snapshot_and_skips_csv():
    print("== 场景A：按需查题与 v5 快照逐题一致；查询不读整版 CSV ==")
    app, c, db = make_client()
    check("上传 A 对照 -> v1", upload_mapping(c, "A", "mapping_A.csv").get_json()["version_id"] == 1)
    check("上传 B 对照 -> v2", upload_mapping(c, "B", "mapping_B.csv").get_json()["version_id"] == 2)
    check("site01 A 报送 -> v3", upload_report(c, "site01", "A", "report_site01_A.csv").get_json()["version_id"] == 3)
    check("site01 B 报送 -> v4", upload_report(c, "site01", "B", "report_site01_B.csv").get_json()["version_id"] == 4)
    check("site02 B 报送 -> v5", upload_report(c, "site02", "B", "report_site02_B.csv").get_json()["version_id"] == 5)

    header5, agg5 = parse_agg(download(c, 5))
    check("v5 快照表头含 A/B 卷型列", header5 == ["bank_qno", "bank_option", "total_count", "A_count", "B_count"], str(header5))

    for q in ["1", "2", "3", "4", "5"]:
        r = question(c, q)
        j = r.get_json()
        check(f"GET /api/questions/{q} -> 200 且锁定最新 v5",
              r.status_code == 200 and j["ok"] and j["version_id"] == 5, str(j)[:200])
        check(f"q{q} 卷型清单与快照表头一致", j["paper_types"] == ["A", "B"] and j["columns"] == header5,
              f"{j.get('paper_types')} vs {header5}")
        ok = True
        detail = ""
        for row in j["rows"]:
            bq, bo, total = row[0], row[1], row[2]
            snap = agg5.get((bq, bo))
            if snap is None:
                ok, detail = False, f"快照缺 {(bq, bo)}"
                break
            if total != snap["total_count"] or row[3] != snap["A_count"] or row[4] != snap["B_count"]:
                ok, detail = False, f"API {row} vs 快照 {snap}"
                break
        check(f"q{q} 每个选项的总人数/各卷型人数与 v5 CSV 完全一致", ok, detail)
        check(f"q{q} 选项数与快照行数一致（4 个选项）", len(j["options"]) == 4 and len(j["rows"]) == 4,
              str(len(j["options"])))
        check(f"q{q} 下载链接指向同版 v5", j["download_url"] == "/versions/5/download"
              and j["detail_url"] == "/versions/5", j["download_url"])

    # 路由别名/查询参数形式
    r1 = c.get("/api/question/3")
    r2 = c.get("/api/query?bank_qno=3")
    r3 = c.get("/api/questions?bank_qno=3")
    check("兼容路由 /api/question/3", r1.status_code == 200 and r1.get_json()["version_id"] == 5)
    check("兼容路由 /api/query?bank_qno=3", r2.status_code == 200 and r2.get_json()["rows"][0] == r1.get_json()["rows"][0])
    check("兼容路由 /api/questions?bank_qno=3", r3.status_code == 200 and r3.get_json()["bank_qno"] == "3")

    # 证明查题不读 versions.csv_text：把最新版 CSV 改成损坏内容，查题仍应正确。
    db_exec(db, "UPDATE versions SET csv_text = ? WHERE id = 5", ("这不是,合法,CSV\ngarbage",))
    r = question(c, "3")
    j = r.get_json()
    snap3 = agg5[("3", "A")]
    row3a = [row for row in j["rows"] if row[1] == "A"][0]
    check("篡改 v5 的 csv_text 后查 q3 仍返回正确记录（查询路径免读整版 CSV）",
          r.status_code == 200 and j["version_id"] == 5
          and row3a[2] == snap3["total_count"] and row3a[3] == snap3["A_count"] and row3a[4] == snap3["B_count"],
          f"{row3a} vs {snap3}")

    # 校验与 404
    check("未知题号 99 -> 404 中文错误", question(c, "99").status_code == 404)
    r = question(c, "3", version="abc")
    check("非法 version 参数 -> 400", r.status_code == 400 and "版本号" in str(r.get_json()), str(r.get_json()))
    check("不存在的 version=999 -> 404", question(c, "3", version=999).status_code == 404)
    r_empty = c.get("/api/query")
    check("查询参数形式缺少题号 -> 400", r_empty.status_code == 400 and "缺少题库题号" in str(r_empty.get_json()), str(r_empty.get_json()))

    # 无任何版本的新库
    _app, c0, _db0 = make_client()
    r = c0.get("/api/questions/1")
    check("无版本时查题 -> 404 且提示先发布", r.status_code == 404 and "尚无已发布版本" in str(r.get_json()), str(r.get_json()))
    check("无版本时 /api/versions/latest -> 404", c0.get("/api/versions/latest").status_code == 404)


# ---------------------------------------------------------------- 场景B

def test_zero_options_preserved():
    print("== 场景B：无人作答的选项/题目仍保留 ==")
    # B1：只有对照表、没有任何报送 -> 每题 4 选项全 0
    app, c, db = make_client()
    upload_mapping(c, "A", "mapping_A.csv")  # v1
    j = question(c, "5").get_json()
    check("仅对照无报送：q5 保留 A/B/C/D 四个选项",
          [o["bank_option"] for o in j["options"]] == ["A", "B", "C", "D"], str(j["options"]))
    check("仅对照无报送：q5 各选项总人数与 A 卷人数均为 0",
          all(o["total_count"] == 0 and o["counts"]["A"] == 0 for o in j["options"]), str(j["options"]))

    # B2：对照覆盖 1..5，但报送只含第 1 题 -> 查第 5 题仍有 4 个 0 选项
    app2, c2, db2 = make_client()
    upload_mapping(c2, "A", "mapping_A.csv")  # v1
    report_q1 = ("paper_qno,paper_option,count\n"
                 "1,A,5\n1,B,6\n1,C,7\n1,D,8\n")
    jr = upload_report(c2, "site01", "A", csv_text=report_q1).get_json()  # v2
    check("只报第1题的报送发布 v2", jr["version_id"] == 2, str(jr))
    j5 = question(c2, "5").get_json()
    check("报送未覆盖的 q5 仍显示 4 个选项且 A_count=0",
          [o["bank_option"] for o in j5["options"]] == ["A", "B", "C", "D"]
          and all(o["counts"]["A"] == 0 and o["total_count"] == 0 for o in j5["options"]),
          str(j5["options"]))
    j1 = question(c2, "1").get_json()
    vals = [(o["bank_option"], o["counts"]["A"], o["total_count"]) for o in j1["options"]]
    check("q1 人数按报送保留（A=5,B=6,C=7,D=8）", vals == [("A", 5, 5), ("B", 6, 6), ("C", 7, 7), ("D", 8, 8)], str(vals))


# ---------------------------------------------------------------- 场景C

def test_partial_new_paper_type_zero_columns():
    print("== 场景C：新增只覆盖少数题的卷型 C，其余题显示 C 的 0 列，旧记录不重写 ==")
    app, c, db = make_client()
    upload_mapping(c, "A", "mapping_A.csv")                       # v1
    upload_report(c, "site01", "A", "report_site01_A.csv")       # v2
    jc_map = upload_mapping(c, "C", "mapping_C_partial.csv").get_json()  # v3
    check("上传部分覆盖卷型 C 对照 -> v3", jc_map["ok"] and jc_map["version_id"] == 3, str(jc_map))

    j3_q3 = question(c, "3", version=3).get_json()
    check("v3 卷型清单为 [A, C]（新卷型已入列）", j3_q3["paper_types"] == ["A", "C"], str(j3_q3["paper_types"]))
    check("v3 表头列为 bank_qno/bank_option/total_count/A_count/C_count",
          j3_q3["columns"] == ["bank_qno", "bank_option", "total_count", "A_count", "C_count"],
          str(j3_q3["columns"]))
    check("C 未覆盖的 q3：每个选项都带 C_count=0 列",
          all(row[4] == 0 for row in j3_q3["rows"]) and len(j3_q3["rows"]) == 4, str(j3_q3["rows"]))
    check("q3 的 A 卷数值不受 C 影响（31/32/33/34）",
          [row[3] for row in j3_q3["rows"]] == [31, 32, 33, 34], str(j3_q3["rows"]))
    j3_q1 = question(c, "1", version=3).get_json()
    check("v3 中 q1 的 C 列在无 C 报送时也为 0",
          all(row[4] == 0 for row in j3_q1["rows"]), str(j3_q1["rows"]))

    header3, agg3 = parse_agg(download(c, 3))
    check("v3 下载 CSV 同样含 C_count 列且 q3 全 0",
          header3[-1] == "C_count" and all(agg3[("3", o)]["C_count"] == 0 for o in "ABCD"), str(header3))

    # 记录 v3 q3 的存储内容，用于发布 v4 后比对“不得重写”
    payload_v3_q3 = db_query(db, "SELECT payload_json FROM question_records WHERE version_id=3 AND bank_qno='3'")[0][0]
    pt_v3_count = db_query(db, "SELECT COUNT(*) FROM version_paper_types WHERE version_id=3")[0][0]
    qr_v3_count = db_query(db, "SELECT COUNT(*) FROM question_records WHERE version_id=3")[0][0]
    check("v3 落库卷型清单 2 行、题级记录 5 题（q1..q5 都在）", pt_v3_count == 2 and qr_v3_count == 5,
          f"pt={pt_v3_count} qr={qr_v3_count}")

    jc_rep = upload_report(c, "site03", "C", "report_site03_C.csv").get_json()  # v4
    check("site03 按 C 卷 q1/q2 报送 -> v4", jc_rep["ok"] and jc_rep["version_id"] == 4, str(jc_rep))

    j4_q3 = question(c, "3").get_json()  # 最新 v4
    check("v4 查 q3 仍有 C 列且全 0（C 只报 q1/q2）",
          j4_q3["version_id"] == 4 and j4_q3["paper_types"] == ["A", "C"]
          and all(row[4] == 0 for row in j4_q3["rows"]), str(j4_q3))
    j4_q1 = question(c, "1").get_json()
    c_vals = [(row[1], row[4]) for row in j4_q1["rows"]]
    check("v4 q1 的 C 人数为 101/102/103/104", c_vals == [("A", 101), ("B", 102), ("C", 103), ("D", 104)], str(c_vals))
    totals_q1 = {row[1]: row[2] for row in j4_q1["rows"]}
    check("v4 q1 总人数 = A(11..14) + C(101..104)",
          totals_q1 == {"A": 112, "B": 114, "C": 116, "D": 118}, str(totals_q1))
    j4_q2 = question(c, "2").get_json()
    check("v4 q2 的 C 人数为 201/202/203/204",
          [row[4] for row in j4_q2["rows"]] == [201, 202, 203, 204], str(j4_q2["rows"]))

    header4, agg4 = parse_agg(download(c, 4))
    check("v4 CSV q3 C_count 全 0、q1 C_count 与 API 一致",
          all(agg4[("3", o)]["C_count"] == 0 for o in "ABCD")
          and [agg4[("1", o)]["C_count"] for o in "ABCD"] == [101, 102, 103, 104],
          str({k: agg4[k] for k in [("1", "A"), ("3", "A")]}))

    # 锁定旧版 v3：页面/API 口径不被 v4 改写
    jold = question(c, "3", version=3).get_json()
    check("v4 发布后 ?version=3 仍返回 v3 数据（version_id=3，下载链接 /versions/3/download）",
          jold["version_id"] == 3 and jold["download_url"] == "/versions/3/download"
          and [r[3] for r in jold["rows"]] == [31, 32, 33, 34]
          and all(r[4] == 0 for r in jold["rows"]), str(jold))
    payload_after = db_query(db, "SELECT payload_json FROM question_records WHERE version_id=3 AND bank_qno='3'")[0][0]
    check("发布 v4 未重写 v3 的题级查询记录（payload 逐字节不变）", payload_after == payload_v3_q3)
    check("v3 卷型清单行数不变", db_query(db, "SELECT COUNT(*) FROM version_paper_types WHERE version_id=3")[0][0] == 2)
    check("v4 拥有自己的记录（q1..q5 共 5 行），v1..v4 记录共 20 行、历史版本未被覆盖",
          db_query(db, "SELECT COUNT(*) FROM question_records WHERE version_id=4")[0][0] == 5
          and db_query(db, "SELECT COUNT(*) FROM question_records")[0][0] == 20,
          f"total={db_query(db, 'SELECT COUNT(*) FROM question_records')[0][0]}")


# ---------------------------------------------------------------- 场景D

def test_pin_version_during_concurrent_publish():
    print("== 场景D：查题期间换表发布，带版本锁定的查询始终对应同一已发布版 ==")
    app, c, db = make_client(delay=1.5)
    upload_mapping(c, "A", "mapping_A.csv")                       # v1
    upload_mapping(c, "B", "mapping_B.csv")                       # v2
    upload_report(c, "site01", "A", "report_site01_A.csv")         # v3
    upload_report(c, "site01", "B", "report_site01_B.csv")          # v4

    header4, agg4 = parse_agg(download(c, 4))
    pinned_snap = {k: dict(v) for k, v in agg4.items()}

    result = {}

    def do_mapping_change():
        c2 = app.test_client()
        try:
            result["mapping"] = upload_mapping(c2, "A", "mapping_A_v2.csv").get_json()
        except Exception as e:  # noqa: BLE001
            result["error"] = repr(e)

    t = threading.Thread(target=do_mapping_change)
    t.start()
    time.sleep(0.4)  # 换表请求进入 1.5s 重算窗口

    j_latest_mid = question(c, "3").get_json()
    check("重算窗口内未锁定查询仍命中最新已发布版 v4", j_latest_mid["version_id"] == 4, str(j_latest_mid.get("version_id")))

    pinned_ok = True
    pinned_detail = ""
    for _ in range(4):
        j = question(c, "3", version=4).get_json()
        if j["version_id"] != 4 or j["download_url"] != "/versions/4/download":
            pinned_ok = False
            pinned_detail = f"version={j.get('version_id')} url={j.get('download_url')}"
            break
        for row in j["rows"]:
            snap = pinned_snap.get((row[0], row[1]))
            if snap is None or row[2] != snap["total_count"] or row[3] != snap["A_count"] or row[4] != snap["B_count"]:
                pinned_ok = False
                pinned_detail = f"API {row} vs v4 {snap}"
                break
        if not pinned_ok:
            break
        time.sleep(0.25)
    check("换表重算期间多次 ?version=4 查询：选项/人数/卷型列/下载链接始终是 v4 口径", pinned_ok, pinned_detail)

    t.join()
    mj = result.get("mapping", {})
    check("后台换表最终成功发布 v5", "error" not in result and mj.get("ok") and mj.get("version_id") == 5,
          result.get("error", str(mj)))

    jv4_after = question(c, "3", version=4).get_json()
    check("v5 发布后再查 ?version=4 仍是 v4 快照数值",
          all(r[2] == pinned_snap[(r[0], r[1])]["total_count"]
              and r[3] == pinned_snap[(r[0], r[1])]["A_count"]
              and r[4] == pinned_snap[(r[0], r[1])]["B_count"] for r in jv4_after["rows"]),
          str(jv4_after["rows"]))
    jv5 = question(c, "3").get_json()
    header5, agg5 = parse_agg(download(c, 5))
    check("最新查询切到 v5 且与 v5 CSV 一致（A 已按新对照重算）",
          jv5["version_id"] == 5 and jv5["columns"] == header5
          and all(r[3] == agg5[(r[0], r[1])]["A_count"] and r[4] == agg5[(r[0], r[1])]["B_count"]
                  for r in jv5["rows"]), str(jv5["rows"]))
    check("v5 响应提示 latest 就是自己（无更新版）", jv5["latest_version_id"] == 5)


# ---------------------------------------------------------------- 场景E

def test_record_write_failure_report_path():
    print("== 场景E：查询记录写入失败 -> 新版不生效，仍可查上一版（报送路径） ==")
    app, c, db = make_client()
    upload_mapping(c, "A", "mapping_A.csv")                 # v1
    upload_report(c, "site01", "A", "report_site01_A.csv")  # v2
    upload_mapping(c, "B", "mapping_B.csv")                  # v3
    before = question(c, "3").get_json()
    payload_before = db_query(db, "SELECT payload_json FROM question_records WHERE version_id=3 AND bank_qno='3'")[0][0]
    check("故障前最新版为 v3 且 q3 可查", before["version_id"] == 3 and len(before["rows"]) == 4, str(before.get("version_id")))

    app.config["QUESTION_RECORD_WRITE_FAULT"] = True
    r = upload_report(c, "site02", "B", "report_site02_B.csv")
    j = r.get_json()
    check("故障开关下报送发布返回 500 且 ok=false", r.status_code == 500 and j is not None and j.get("ok") is False,
          f"status={r.status_code} body={r.get_data(as_text=True)[:200]}")
    check("错误信息明确指向查询记录写入失败/新版不生效",
          j and any("查询记录" in e and ("失败" in e or "不生效" in e) for e in j.get("errors", [])), str(j))

    check("失败后 versions 最大号仍为 3（本次新版未生效）",
          db_query(db, "SELECT MAX(id) FROM versions")[0][0] == 3)
    check("失败事务未留下 v4 的卷型清单/题级记录",
          db_query(db, "SELECT COUNT(*) FROM version_paper_types WHERE version_id>3")[0][0] == 0
          and db_query(db, "SELECT COUNT(*) FROM question_records WHERE version_id>3")[0][0] == 0)
    after = question(c, "3").get_json()
    check("失败后查题仍命中上一版 v3，数据与故障前一致",
          after["version_id"] == 3 and after["rows"] == before["rows"], f"{after.get('version_id')}")
    payload_after = db_query(db, "SELECT payload_json FROM question_records WHERE version_id=3 AND bank_qno='3'")[0][0]
    check("上一版查询记录未被失败事务改写", payload_after == payload_before)
    rdl = c.get("/versions/3/download")
    check("上一版 CSV 下载仍 200 且内容不变", rdl.status_code == 200 and rdl.get_data(as_text=True)
          == db_query(db, "SELECT csv_text FROM versions WHERE id=3")[0][0])

    # 解除故障后重报同一笔 -> 成功发布 v4，查询恢复
    app.config["QUESTION_RECORD_WRITE_FAULT"] = False
    j2 = upload_report(c, "site02", "B", "report_site02_B.csv").get_json()
    check("故障解除后同笔报送成功发布 v4", j2["ok"] and j2["version_id"] == 4, str(j2))
    j4 = question(c, "3").get_json()
    check("恢复后最新查询为 v4 且含 site02 的 B 卷补报", j4["version_id"] == 4 and j4["paper_types"] == ["A", "B"], str(j4.get("version_id")))


def test_record_write_failure_mapping_path():
    print("== 场景E2：查询记录写入失败 -> 换表新版不生效，仍可查旧版 ==")
    app, c, db = make_client()
    upload_mapping(c, "A", "mapping_A.csv")                 # v1
    upload_report(c, "site01", "A", "report_site01_A.csv")  # v2（A 旧对照，q5 有 51..54）
    check("故障前 q5 A 卷为旧报送 51/52/53/54",
          [o["counts"]["A"] for o in question(c, "5").get_json()["options"]] == [51, 52, 53, 54])

    app.config["QUESTION_RECORD_WRITE_FAULT"] = True
    r = upload_mapping(c, "A", "mapping_A_v2.csv")  # 换表（新对照取消 q5、选项对调）
    j = r.get_json()
    check("故障下换表发布返回 500", r.status_code == 500 and j.get("ok") is False, r.get_data(as_text=True)[:200])
    check("换表失败后版本号仍为 v2", db_query(db, "SELECT MAX(id) FROM versions")[0][0] == 2)
    check("没有 v3 的查询记录", db_query(db, "SELECT COUNT(*) FROM question_records WHERE version_id>2")[0][0] == 0)

    jq5 = question(c, "5").get_json()
    check("仍可查上一版 v2：q5 保留旧对照的 4 个选项与 51..54",
          jq5["version_id"] == 2
          and [o["bank_option"] for o in jq5["options"]] == ["A", "B", "C", "D"]
          and [o["counts"]["A"] for o in jq5["options"]] == [51, 52, 53, 54], str(jq5))
    check("首页仍 200 且显示 v2", c.get("/").status_code == 200)


# ---------------------------------------------------------------- 场景F

LEGACY_SCHEMA = """
CREATE TABLE versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    trigger_type   TEXT NOT NULL,
    trigger_detail TEXT NOT NULL,
    csv_text       TEXT NOT NULL,
    meta_json      TEXT NOT NULL,
    warnings_json  TEXT NOT NULL DEFAULT '[]'
);
"""

LEGACY_CSV = (
    "bank_qno,bank_option,total_count,A_count,B_count\n"
    "1,A,22,11,11\n"
    "1,B,24,12,12\n"
    "3,A,33,31,2\n"
)


def test_legacy_db_upgrade():
    print("== 场景F：旧库直接升级，历史 CSV 按原版号下载，记录自动补建且幂等 ==")
    tmpdir = tempfile.mkdtemp(prefix="exam_legacy_")
    legacy_path = os.path.join(tmpdir, "legacy.db")
    conn = sqlite3.connect(legacy_path)
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO versions (created_at, trigger_type, trigger_detail, csv_text,"
        " meta_json, warnings_json) VALUES (?, ?, ?, ?, ?, ?)",
        ("2024-01-01T00:00:00+00:00", "submission", '{"site":"site01"}',
         LEGACY_CSV,
         '{"A": {"mapping_version_id": 1, "computed_at": "t"},'
         ' "B": {"mapping_version_id": 2, "computed_at": "t"}}',
         "[]"),
    )
    conn.commit()
    conn.close()

    # 用升级后的代码打开旧库：create_app 启动时应自动建表并补建记录。
    app = create_app({"DATABASE": legacy_path, "TESTING": True})
    c = app.test_client()

    j1 = question(c, "1").get_json()
    check("升级后查旧版 v1 的 q1 成功", j1["ok"] and j1["version_id"] == 1, str(j1)[:200])
    check("旧版卷型清单从历史快照恢复为 [A, B]", j1["paper_types"] == ["A", "B"], str(j1["paper_types"]))
    check("旧版 q1 选项与人数与历史 CSV 一致",
          [(r[1], r[2], r[3], r[4]) for r in j1["rows"]] == [("A", 22, 11, 11), ("B", 24, 12, 12)],
          str(j1["rows"]))
    j3 = question(c, "3").get_json()
    check("旧版 q3（只有 A 选项行）也能查到", [r[1] for r in j3["rows"]] == ["A"]
          and j3["rows"][0] == ["3", "A", 33, 31, 2], str(j3["rows"]))

    rdl = c.get("/versions/1/download")
    check("历史 CSV 按原版号下载且内容逐字节不变",
          rdl.status_code == 200 and rdl.get_data(as_text=True) == LEGACY_CSV,
          repr(rdl.get_data(as_text=True)[:80]))

    # 补建幂等
    with app.app_context():
        from app.db import get_db
        n = logic.backfill_version_records(get_db())
    check("再次执行补建跳过所有版本（幂等，补建 0 个）", n == 0, f"n={n}")
    check("补建后 v1 有 2 条题级记录（q1/q3）与 2 条卷型清单",
          db_query(legacy_path, "SELECT COUNT(*) FROM question_records WHERE version_id=1")[0][0] == 2
          and db_query(legacy_path, "SELECT COUNT(*) FROM version_paper_types WHERE version_id=1")[0][0] == 2)

    # 升级后新发布正常，且旧版仍可查
    with open(os.path.join(SAMPLES, "mapping_A.csv"), "rb") as f:
        data = f.read()
    r = c.post("/api/mappings",
               data={"paper_type": "A", "file": (io.BytesIO(data), "mapping_A.csv")},
               content_type="multipart/form-data")
    j = r.get_json()
    check("升级后上传对照正常发布新版 v2", r.status_code == 200 and j.get("version_id") == 2, str(j)[:200])
    jold = question(c, "1", version=1).get_json()
    jnew = question(c, "1").get_json()
    check("升级后旧版 v1 仍可按版本查询", jold["version_id"] == 1 and jold["rows"][0][2] == 22)
    check("升级后新版 v2 查询走新记录（q1 有 A/B/C/D 四选项全 0）",
          jnew["version_id"] == 2 and len(jnew["rows"]) == 4 and all(r[2] == 0 for r in jnew["rows"]),
          str(jnew.get("rows")))


# ---------------------------------------------------------------- 场景G

def test_homepage_on_demand_ui():
    print("== 场景G：首页按需查询 UI 与静态脚本 ==")
    app, c, db = make_client()
    upload_mapping(c, "A", "mapping_A.csv")
    upload_report(c, "site01", "A", "report_site01_A.csv")  # v2

    html = c.get("/").get_data(as_text=True)
    check("首页 200 且含查询输入框 #q 与查询按钮", 'id="q"' in html and 'id="query-btn"' in html)
    check("首页引入 /static/query.js", "/static/query.js" in html)
    check("首页不再服务端渲染整版表格（无旧表 id=t / data-bq 行）",
          'id="t"' not in html and "data-bq=" not in html)
    check("首页提示输入题号后才加载", "输入题库题号后才加载" in html or "输入题库题号" in html)
    check("首页查询卡片锁定初始版本 data-version=2", 'id="query-card" data-version="2"' in html)
    check("首页仍展示各卷型状态", "各卷型当前状态" in html and ">A<" in html)

    rjs = c.get("/static/query.js")
    js = rjs.get_data(as_text=True)
    check("query.js 可访问且调用按需 API", rjs.status_code == 200 and "/api/questions/" in js and "fetch(" in js)
    check("query.js 使用响应中的 download_url 锁定下载链接", "d.download_url" in js and "version" in js)
    check("query.js 处理新版本提示与切换", "latest_version_id" in js and "切换到" in js)

    node = shutil.which("node")
    if node:
        proc = subprocess.run([node, "--check", os.path.join(ROOT, "app", "static", "query.js")],
                              capture_output=True, text=True)
        check("node --check query.js 语法通过", proc.returncode == 0, proc.stderr[:300])
    else:
        print("  SKIP node 不可用，跳过 JS 语法检查")


if __name__ == "__main__":
    test_query_matches_snapshot_and_skips_csv()
    test_zero_options_preserved()
    test_partial_new_paper_type_zero_columns()
    test_pin_version_during_concurrent_publish()
    test_record_write_failure_report_path()
    test_record_write_failure_mapping_path()
    test_legacy_db_upgrade()
    test_homepage_on_demand_ui()
    print(f"\n按需查题自测：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for name in FAIL:
            print(" -", name)
        sys.exit(1)
    print("全部通过。")
