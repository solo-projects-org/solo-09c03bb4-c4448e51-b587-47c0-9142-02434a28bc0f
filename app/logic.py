"""核心业务逻辑：CSV 解析、对照表更换、考点报送、重算与版本发布。"""
import csv
import io
import json
import time
from datetime import datetime, timezone

# 表头别名：同时接受英文与中文表头。
MAPPING_HEADER_ALIASES = {
    "paper_qno": ("paper_qno", "卷面题号"),
    "paper_option": ("paper_option", "卷面选项"),
    "bank_qno": ("bank_qno", "题库题号"),
    "bank_option": ("bank_option", "题库选项"),
}
REPORT_HEADER_ALIASES = {
    "paper_qno": ("paper_qno", "卷面题号"),
    "paper_option": ("paper_option", "卷面选项"),
    "count": ("count", "作答人数", "人数"),
}


class ValidationError(Exception):
    """整笔退回：errors 为可读的中文错误列表。"""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors[:5]))


class QuestionRecordWriteError(RuntimeError):
    """题级查询记录写入失败：发布事务必须整体回滚，本次新版不生效。"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- CSV 解析

def _read_text(file_storage):
    raw = file_storage.read()
    try:
        return raw.decode("utf-8-sig")  # 兼容带 BOM 的 UTF-8
    except UnicodeDecodeError:
        raise ValidationError(["CSV 编码必须是 UTF-8"])


def _parse_table(text, aliases):
    reader = csv.reader(io.StringIO(text))
    header = None
    for rec in reader:
        if rec and any(c.strip() for c in rec):
            header = [c.strip() for c in rec]
            break
    if header is None:
        raise ValidationError(["CSV 为空或缺少表头"])
    col_idx = {}
    for canon, names in aliases.items():
        for i, h in enumerate(header):
            if h in names:
                col_idx[canon] = i
                break
        if canon not in col_idx:
            raise ValidationError(
                [f"缺少必需列 {canon}（可用表头：{' / '.join(names)}）"]
            )
    rows = []
    for lineno, rec in enumerate(reader, start=2):
        if not rec or all(not c.strip() for c in rec):
            continue

        def get(canon, rec=rec):
            i = col_idx[canon]
            return rec[i].strip() if i < len(rec) else ""

        rows.append((lineno, {k: get(k) for k in aliases}))
    if not rows:
        raise ValidationError(["CSV 没有数据行"])
    return rows


def parse_mapping_csv(file_storage):
    """对照表：卷面题号,卷面选项,题库题号,题库选项。"""
    rows = _parse_table(_read_text(file_storage), MAPPING_HEADER_ALIASES)
    out, seen, errors = [], {}, []
    for lineno, r in rows:
        key = (r["paper_qno"], r["paper_option"])
        if not all(r.values()):
            errors.append(f"第{lineno}行存在空字段")
            continue
        if key in seen:
            errors.append(
                f"第{lineno}行与第{seen[key]}行重复：卷面题号{key[0]} 选项{key[1]}"
            )
            continue
        seen[key] = lineno
        out.append(r)
    if errors:
        raise ValidationError(errors)
    return out


def parse_report_csv(file_storage):
    """报送表：卷面题号,卷面选项,作答人数。"""
    rows = _parse_table(_read_text(file_storage), REPORT_HEADER_ALIASES)
    out, seen, errors = [], {}, []
    for lineno, r in rows:
        key = (r["paper_qno"], r["paper_option"])
        if not r["paper_qno"] or not r["paper_option"]:
            errors.append(f"第{lineno}行卷面题号/选项为空")
            continue
        if key in seen:
            errors.append(
                f"第{lineno}行与第{seen[key]}行重复：卷面题号{key[0]} 选项{key[1]}"
            )
            continue
        try:
            count = int(r["count"])
            if count < 0:
                raise ValueError
        except ValueError:
            errors.append(f"第{lineno}行作答人数不是非负整数：{r['count']!r}")
            continue
        seen[key] = lineno
        out.append({"paper_qno": key[0], "paper_option": key[1], "count": count})
    if errors:
        raise ValidationError(errors)
    return out


# ---------------------------------------------------------------- 对照表

def active_mapping_id(conn, paper_type):
    row = conn.execute(
        "SELECT id FROM mapping_versions WHERE paper_type = ? AND active = 1",
        (paper_type,),
    ).fetchone()
    return row["id"] if row else None


def replace_mapping(conn, paper_type, rows, filename):
    """整表更换某卷型的对照表（须在写事务内调用）。返回新对照版本号。"""
    conn.execute(
        "UPDATE mapping_versions SET active = 0 WHERE paper_type = ?", (paper_type,)
    )
    cur = conn.execute(
        "INSERT INTO mapping_versions (paper_type, uploaded_at, filename, active)"
        " VALUES (?, ?, ?, 1)",
        (paper_type, now_iso(), filename),
    )
    mvid = cur.lastrowid
    conn.executemany(
        "INSERT INTO mapping_rows (mapping_version_id, paper_qno, paper_option,"
        " bank_qno, bank_option) VALUES (?, ?, ?, ?, ?)",
        [
            (mvid, r["paper_qno"], r["paper_option"], r["bank_qno"], r["bank_option"])
            for r in rows
        ],
    )
    return mvid


# ---------------------------------------------------------------- 考点报送

def submit_report(conn, site, paper_type, rows, filename):
    """考点报送：同一考点同一卷型整表替换。

    任一卷面题找不到对照即抛 ValidationError，调用方回滚——整笔退回，
    不改对照也不改统计。须在写事务内调用。
    """
    mvid = active_mapping_id(conn, paper_type)
    if mvid is None:
        raise ValidationError([f"卷型 {paper_type} 尚未上传对照表，无法报送"])
    valid = {
        (r["paper_qno"], r["paper_option"])
        for r in conn.execute(
            "SELECT paper_qno, paper_option FROM mapping_rows"
            " WHERE mapping_version_id = ?",
            (mvid,),
        )
    }
    unmapped = [
        (r["paper_qno"], r["paper_option"])
        for r in rows
        if (r["paper_qno"], r["paper_option"]) not in valid
    ]
    if unmapped:
        raise ValidationError(
            [f"卷面题号{q} 选项{o} 在当前对照表中找不到对应项" for q, o in unmapped]
        )
    cur = conn.execute(
        "INSERT INTO reports (site, paper_type, submitted_at, filename)"
        " VALUES (?, ?, ?, ?)",
        (site, paper_type, now_iso(), filename),
    )
    rid = cur.lastrowid
    conn.executemany(
        "INSERT INTO report_rows (report_id, paper_qno, paper_option, count)"
        " VALUES (?, ?, ?, ?)",
        [(rid, r["paper_qno"], r["paper_option"], r["count"]) for r in rows],
    )
    conn.execute(
        "INSERT INTO effective_reports (site, paper_type, report_id) VALUES (?, ?, ?)"
        " ON CONFLICT (site, paper_type) DO UPDATE SET report_id = excluded.report_id",
        (site, paper_type, rid),
    )
    return rid, mvid


# ---------------------------------------------------------------- 重算与发布

def compute_contribution(conn, paper_type, delay=0.0):
    """用当前生效对照表 + 各考点最后生效报表，重算某卷型的题库维度贡献。

    只读（外加人为延时），不持写锁；返回 (对照版本号, 贡献dict, 警告列表)。
    找不到对照的历史报送行会被剔除并记入警告。
    """
    if delay > 0:
        time.sleep(delay)  # 演示/测试用：模拟换表后的重算耗时
    mvid = active_mapping_id(conn, paper_type)
    mapping = {}
    if mvid is not None:
        for r in conn.execute(
            "SELECT paper_qno, paper_option, bank_qno, bank_option"
            " FROM mapping_rows WHERE mapping_version_id = ?",
            (mvid,),
        ):
            mapping[(r["paper_qno"], r["paper_option"])] = (
                r["bank_qno"],
                r["bank_option"],
            )
    report_rows = conn.execute(
        "SELECT er.site, rr.paper_qno, rr.paper_option, rr.count"
        " FROM effective_reports er"
        " JOIN report_rows rr ON rr.report_id = er.report_id"
        " WHERE er.paper_type = ?",
        (paper_type,),
    ).fetchall()
    contrib, warnings = {}, []
    for r in report_rows:
        key = (r["paper_qno"], r["paper_option"])
        target = mapping.get(key)
        if target is None:
            warnings.append(
                {
                    "site": r["site"],
                    "paper_qno": key[0],
                    "paper_option": key[1],
                    "count": r["count"],
                }
            )
            continue
        contrib[target] = contrib.get(target, 0) + r["count"]
    return mvid, contrib, warnings


def _sort_key(value):
    return (0, int(value)) if str(value).isdigit() else (1, str(value))


def store_state_and_publish(conn, paper_type, mvid, contrib, warnings,
                            trigger_type, trigger_detail,
                            fault_question_records=False):
    """写入某卷型最新贡献，并以“各卷型当前状态”发布一个新版本快照。

    须在写事务内调用（事务很短，全局串行）。返回新版本号。

    同一事务内还会落盘按需查题所需的两份窄数据：
    - version_paper_types：本版卷型清单（顺序与 CSV 表头一致）；
    - question_records：每道题库题号一条汇总记录，包含该题在本版汇总中的
      全部题库选项（无人作答记 0）以及每个卷型列的人数——新增卷型只覆盖
      少数题时，其余题的记录里照样带新卷型的 0 列。
    若 question_records 写入失败（含故障注入），异常向上抛出，由调用方
    回滚整个事务：versions 行也不会留下，本次新版不生效，查题仍命中上一版。
    记录按新 version_id 插入，永不 UPDATE/DELETE 历史版本的记录。
    """
    contrib_list = [
        [bq, bo, c]
        for (bq, bo), c in sorted(
            contrib.items(), key=lambda kv: (_sort_key(kv[0][0]), _sort_key(kv[0][1]))
        )
    ]
    conn.execute(
        "INSERT INTO paper_state (paper_type, mapping_version_id, contribution_json,"
        " warnings_json, computed_at) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT (paper_type) DO UPDATE SET"
        "   mapping_version_id = excluded.mapping_version_id,"
        "   contribution_json  = excluded.contribution_json,"
        "   warnings_json      = excluded.warnings_json,"
        "   computed_at        = excluded.computed_at",
        (
            paper_type,
            mvid,
            json.dumps(contrib_list, ensure_ascii=False),
            json.dumps(warnings, ensure_ascii=False),
            now_iso(),
        ),
    )
    states = conn.execute(
        "SELECT * FROM paper_state ORDER BY paper_type"
    ).fetchall()
    # 汇总口径：各卷型当前生效对照表覆盖到的全部题库题号/选项（无作答记 0），
    # 并集上叠加各卷型贡献。
    universe = set()
    for r in conn.execute(
        "SELECT DISTINCT mr.bank_qno, mr.bank_option FROM mapping_rows mr"
        " JOIN mapping_versions mv ON mv.id = mr.mapping_version_id"
        " WHERE mv.active = 1"
    ):
        universe.add((r["bank_qno"], r["bank_option"]))
    paper_types = [s["paper_type"] for s in states]
    per_pt, meta, all_warnings = {}, {}, []
    for s in states:
        pt_contrib = {}
        for bq, bo, c in json.loads(s["contribution_json"]):
            pt_contrib[(bq, bo)] = c
            universe.add((bq, bo))
        per_pt[s["paper_type"]] = pt_contrib
        meta[s["paper_type"]] = {
            "mapping_version_id": s["mapping_version_id"],
            "computed_at": s["computed_at"],
        }
        for w in json.loads(s["warnings_json"]):
            all_warnings.append({"paper_type": s["paper_type"], **w})
    totals = {}
    for pt in paper_types:
        for (bq, bo), c in per_pt[pt].items():
            totals[(bq, bo)] = totals.get((bq, bo), 0) + c

    ordered_pairs = sorted(
        universe, key=lambda k: (_sort_key(k[0]), _sort_key(k[1]))
    )

    # 1) 版本 CSV 快照（口径与历史完全一致，下载接口仍直接取它）。
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        ["bank_qno", "bank_option", "total_count"]
        + [f"{pt}_count" for pt in paper_types]
    )
    for bq, bo in ordered_pairs:
        writer.writerow(
            [bq, bo, totals.get((bq, bo), 0)]
            + [per_pt[pt].get((bq, bo), 0) for pt in paper_types]
        )
    cur = conn.execute(
        "INSERT INTO versions (created_at, trigger_type, trigger_detail, csv_text,"
        " meta_json, warnings_json) VALUES (?, ?, ?, ?, ?, ?)",
        (
            now_iso(),
            trigger_type,
            json.dumps(trigger_detail, ensure_ascii=False),
            buf.getvalue(),
            json.dumps(meta, ensure_ascii=False),
            json.dumps(all_warnings, ensure_ascii=False),
        ),
    )
    vid = cur.lastrowid

    # 2) 本版卷型清单（顺序与 CSV 表头一致）。
    conn.executemany(
        "INSERT INTO version_paper_types"
        " (version_id, paper_type, ordinal, mapping_version_id)"
        " VALUES (?, ?, ?, ?)",
        [
            (vid, pt, ordinal, meta.get(pt, {}).get("mapping_version_id"))
            for ordinal, pt in enumerate(paper_types)
        ],
    )

    # 3) 每题一条汇总记录：保留该版全部选项与全部卷型列（缺省 0）。
    options_by_qno = {}
    for bq, bo in ordered_pairs:
        options_by_qno.setdefault(bq, []).append(
            {
                "bank_option": bo,
                "total_count": totals.get((bq, bo), 0),
                "counts": {pt: per_pt[pt].get((bq, bo), 0) for pt in paper_types},
            }
        )
    if fault_question_records:
        # 演示/测试钩子：模拟查询记录存储写入失败。此处抛出后由路由回滚整笔发布。
        raise QuestionRecordWriteError(
            "模拟故障：题级查询记录（question_records）写入失败，发布事务回滚"
        )
    conn.executemany(
        "INSERT INTO question_records (version_id, bank_qno, payload_json)"
        " VALUES (?, ?, ?)",
        [
            (
                vid,
                bq,
                json.dumps(
                    {"bank_qno": bq, "options": options_by_qno[bq]},
                    ensure_ascii=False,
                ),
            )
            for bq in sorted(options_by_qno, key=_sort_key)
        ],
    )
    return vid


# ---------------------------------------------------------------- 按需查题

def latest_version_id(conn):
    row = conn.execute("SELECT MAX(id) AS mid FROM versions").fetchone()
    return row["mid"] if row is not None and row["mid"] is not None else None


def get_version_row(conn, version_id):
    """查题路径只取版本元信息；刻意不 SELECT csv_text（免读整版 CSV）。"""
    return conn.execute(
        "SELECT id, created_at, trigger_type, trigger_detail, warnings_json"
        " FROM versions WHERE id = ?",
        (version_id,),
    ).fetchone()


def get_version_paper_types(conn, version_id):
    """本版卷型清单（按发布时列序）。"""
    return [
        r["paper_type"]
        for r in conn.execute(
            "SELECT paper_type FROM version_paper_types"
            " WHERE version_id = ? ORDER BY ordinal, paper_type",
            (version_id,),
        )
    ]


def get_question_record(conn, version_id, bank_qno):
    """只读该题的汇总记录（单行 JSON）；不触碰 versions.csv_text。"""
    row = conn.execute(
        "SELECT payload_json FROM question_records"
        " WHERE version_id = ? AND bank_qno = ?",
        (version_id, bank_qno),
    ).fetchone()
    return json.loads(row["payload_json"]) if row is not None else None


def query_question(conn, bank_qno, version_id=None):
    """按需查一题的窄读取入口。

    只做两类读取：该 (版本, 题库题号) 的 question_records 行，以及该版本的
    version_paper_types 清单；不读取整版 CSV。version_id 为 None 时取最新版。
    返回 None 表示版本不存在；record 为 None 表示该版汇总中没有这道题。
    """
    if version_id is None:
        version_id = latest_version_id(conn)
    if version_id is None:
        return None
    version = get_version_row(conn, version_id)
    if version is None:
        return None
    return {
        "version": version,
        "paper_types": get_version_paper_types(conn, version_id),
        "record": get_question_record(conn, version_id, bank_qno),
        "latest_id": latest_version_id(conn),
    }


def backfill_version_records(conn):
    """旧库直接升级：为缺少题级记录的历史版本按其原版 CSV 快照补建窄数据。

    仅在应用启动时执行一次（幂等：已补建的版本跳过）。在线查题路径仍然只
    读 question_records / version_paper_types，不读 CSV。返回补建的版本数。
    """
    missing = conn.execute(
        "SELECT v.id, v.csv_text, v.meta_json FROM versions v"
        " WHERE NOT EXISTS ("
        "   SELECT 1 FROM version_paper_types vp WHERE vp.version_id = v.id"
        " ) ORDER BY v.id"
    ).fetchall()
    for v in missing:
        parsed = list(csv.reader(io.StringIO(v["csv_text"])))
        if not parsed:
            continue
        header = parsed[0]
        paper_types = [
            h[: -len("_count")] if h.endswith("_count") else h
            for h in header[3:]
        ]
        meta = json.loads(v["meta_json"] or "{}")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "INSERT OR IGNORE INTO version_paper_types"
                " (version_id, paper_type, ordinal, mapping_version_id)"
                " VALUES (?, ?, ?, ?)",
                [
                    (
                        v["id"],
                        pt,
                        ordinal,
                        (meta.get(pt) or {}).get("mapping_version_id"),
                    )
                    for ordinal, pt in enumerate(paper_types)
                ],
            )
            options_by_qno = {}
            for rec in parsed[1:]:
                bq, bo, total = rec[0], rec[1], int(rec[2])
                counts = {
                    pt: int(rec[3 + i]) if 3 + i < len(rec) else 0
                    for i, pt in enumerate(paper_types)
                }
                options_by_qno.setdefault(bq, []).append(
                    {"bank_option": bo, "total_count": total, "counts": counts}
                )
            conn.executemany(
                "INSERT OR IGNORE INTO question_records (version_id, bank_qno, payload_json)"
                " VALUES (?, ?, ?)",
                [
                    (
                        v["id"],
                        bq,
                        json.dumps(
                            {"bank_qno": bq, "options": options_by_qno[bq]},
                            ensure_ascii=False,
                        ),
                    )
                    for bq in sorted(options_by_qno, key=_sort_key)
                ],
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return len(missing)
