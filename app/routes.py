"""HTTP 路由：页面 + JSON API。"""
import csv
import io
import json

from flask import (
    Blueprint, Response, abort, current_app, jsonify, render_template, request,
)

from . import logic
from .db import get_db

bp = Blueprint("main", __name__)


def _paper_lock(paper_type):
    return current_app.extensions["paper_locks"].get(paper_type)


def _csv_rows(csv_text):
    return list(csv.reader(io.StringIO(csv_text)))


# ------------------------------------------------------------------ 页面

@bp.get("/")
def index():
    """首页只渲染版本概况与按需查询框；不再读取/解析整版 CSV 表格。"""
    conn = get_db()
    version = conn.execute(
        "SELECT id, created_at, trigger_type, trigger_detail, warnings_json"
        " FROM versions ORDER BY id DESC LIMIT 1"
    ).fetchone()
    states = conn.execute(
        "SELECT * FROM paper_state ORDER BY paper_type"
    ).fetchall()
    warnings = json.loads(version["warnings_json"]) if version else []
    return render_template(
        "index.html", version=version, warnings=warnings, states=states,
    )


@bp.get("/upload/mapping")
def upload_mapping_page():
    return render_template("upload_mapping.html")


@bp.get("/upload/report")
def upload_report_page():
    return render_template("upload_report.html")


@bp.get("/versions")
def versions():
    conn = get_db()
    items = []
    for v in conn.execute(
        "SELECT id, created_at, trigger_type, trigger_detail, warnings_json"
        " FROM versions ORDER BY id DESC"
    ):
        items.append(
            {
                "id": v["id"],
                "created_at": v["created_at"],
                "trigger_type": v["trigger_type"],
                "trigger_detail": json.loads(v["trigger_detail"]),
                "warnings": json.loads(v["warnings_json"]),
            }
        )
    return render_template("versions.html", versions=items)


@bp.get("/versions/<int:vid>")
def version_detail(vid):
    conn = get_db()
    v = conn.execute("SELECT * FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return render_template(
        "version_detail.html",
        version=v,
        rows=_csv_rows(v["csv_text"]),
        meta=json.loads(v["meta_json"]),
        trigger=json.loads(v["trigger_detail"]),
        warnings=json.loads(v["warnings_json"]),
    )


@bp.get("/versions/<int:vid>/download")
def version_download(vid):
    """按版号下载当时的汇总 CSV：直接取快照，不重算。"""
    conn = get_db()
    v = conn.execute("SELECT csv_text FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return Response(
        v["csv_text"],
        mimetype="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=aggregate_v{vid}.csv"
        },
    )


# ------------------------------------------------------------------ JSON API

@bp.get("/api/versions/latest")
def api_latest_version():
    """轻量最新版本元信息（不含 CSV），供首页轮询与版本锁定提示。"""
    conn = get_db()
    v = conn.execute(
        "SELECT id, created_at, trigger_type, trigger_detail"
        " FROM versions ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if v is None:
        return jsonify(ok=False, errors=["尚无已发布版本"]), 404
    return jsonify(
        ok=True,
        id=v["id"],
        created_at=v["created_at"],
        trigger_type=v["trigger_type"],
        trigger_detail=json.loads(v["trigger_detail"]),
    )


@bp.get("/api/versions/<int:vid>")
def api_version(vid):
    conn = get_db()
    v = conn.execute("SELECT * FROM versions WHERE id = ?", (vid,)).fetchone()
    if v is None:
        abort(404)
    return jsonify(
        id=v["id"],
        created_at=v["created_at"],
        trigger_type=v["trigger_type"],
        trigger_detail=json.loads(v["trigger_detail"]),
        csv_text=v["csv_text"],
        meta=json.loads(v["meta_json"]),
        warnings=json.loads(v["warnings_json"]),
    )


def _log_question_query(conn, vid, qno):
    """按需查题留痕（仅追加；失败不影响查题结果）。"""
    try:
        conn.execute(
            "INSERT INTO query_log (version_id, bank_qno, queried_at, user_agent)"
            " VALUES (?, ?, ?, ?)",
            (
                vid,
                qno,
                logic.now_iso(),
                (request.headers.get("User-Agent") or "")[:200],
            ),
        )
    except Exception:
        pass


def _question_response(conn, qno, version_raw):
    """组装单题按需查询响应。窄读取：question_records 单行 + 本版卷型清单。"""
    qno = (qno or "").strip()
    if not qno:
        return jsonify(ok=False, errors=["缺少题库题号 bank_qno"]), 400
    vid = None
    if version_raw not in (None, ""):
        try:
            vid = int(version_raw)
        except (TypeError, ValueError):
            return (
                jsonify(ok=False, errors=[f"版本号必须是整数：{version_raw!r}"]),
                400,
            )
    result = logic.query_question(conn, qno, vid)
    if result is None:
        if vid is not None:
            return jsonify(ok=False, errors=[f"版本 v{vid} 不存在"]), 404
        return jsonify(
            ok=False, errors=["尚无已发布版本，请先上传对照表并完成报送"]
        ), 404
    version = result["version"]
    if result["record"] is None:
        return jsonify(
            ok=False,
            errors=[
                f"版本 v{version['id']} 的汇总中没有题库题号 {qno}："
                "该题不在本版对照表/贡献覆盖范围内"
            ],
        ), 404

    paper_types = result["paper_types"]
    options = result["record"]["options"]
    columns = (
        ["bank_qno", "bank_option", "total_count"]
        + [f"{pt}_count" for pt in paper_types]
    )
    rows = [
        [
            qno,
            opt["bank_option"],
            opt.get("total_count", sum(opt.get("counts", {}).values())),
        ]
        + [opt.get("counts", {}).get(pt, 0) for pt in paper_types]
        for opt in options
    ]
    _log_question_query(conn, version["id"], qno)
    return jsonify(
        ok=True,
        bank_qno=qno,
        version_id=version["id"],
        latest_version_id=result["latest_id"],
        created_at=version["created_at"],
        trigger_type=version["trigger_type"],
        paper_types=paper_types,
        columns=columns,
        options=options,
        rows=rows,
        # 页面据此渲染下载链接，保证选项/人数/卷型列/下载链接同属一个已发布版。
        download_url=f"/versions/{version['id']}/download",
        detail_url=f"/versions/{version['id']}",
    )


@bp.get("/api/questions/<bank_qno>")
@bp.get("/api/question/<bank_qno>")
def api_question_by_path(bank_qno):
    """按需查一题：GET /api/questions/3[?version=5]（兼容 /api/question/3）。"""
    conn = get_db()
    version_raw = request.args.get("version") or request.args.get("version_id")
    return _question_response(conn, bank_qno, version_raw)


@bp.get("/api/query")
@bp.get("/api/questions")
def api_question_by_query():
    """按需查一题的查询参数形式：GET /api/query?bank_qno=3[&version=5]。"""
    qno = (
        request.args.get("bank_qno")
        or request.args.get("q")
        or request.args.get("qno")
    )
    conn = get_db()
    version_raw = request.args.get("version") or request.args.get("version_id")
    return _question_response(conn, qno, version_raw)


@bp.post("/api/mappings")
def api_upload_mapping():
    """上传/更换某卷型的对照表 CSV，成功后重算该卷型并发布新版本。"""
    paper_type = (request.form.get("paper_type") or "").strip()
    f = request.files.get("file")
    if not paper_type:
        return jsonify(ok=False, errors=["缺少卷型 paper_type"]), 400
    if f is None or not f.filename:
        return jsonify(ok=False, errors=["缺少对照表文件 file"]), 400
    try:
        rows = logic.parse_mapping_csv(f)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400

    fault = bool(current_app.config.get("QUESTION_RECORD_WRITE_FAULT", False))
    with _paper_lock(paper_type):  # 只阻塞本卷型
        conn = get_db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            mvid = logic.replace_mapping(conn, paper_type, rows, f.filename)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        # 重算在写事务之外进行：其他卷型的报送/发布不必等待。
        delay = current_app.config["MAPPING_RECOMPUTE_DELAY_SECONDS"]
        mvid2, contrib, warnings = logic.compute_contribution(
            conn, paper_type, delay=delay
        )
        conn.execute("BEGIN IMMEDIATE")
        try:
            vid = logic.store_state_and_publish(
                conn, paper_type, mvid2, contrib, warnings,
                "mapping",
                {
                    "paper_type": paper_type,
                    "mapping_version_id": mvid,
                    "filename": f.filename,
                },
                fault_question_records=fault,
            )
            conn.commit()
        except logic.QuestionRecordWriteError as e:
            # 查询记录写入失败：发布事务已回滚，versions 无新版，仍可查上一版。
            conn.rollback()
            return jsonify(
                ok=False,
                errors=[str(e), "查询记录写入失败：本次新版不生效，仍可查询上一版"],
            ), 500
        except Exception:
            conn.rollback()
            raise
    return jsonify(
        ok=True, mapping_version_id=mvid, version_id=vid, warnings=warnings
    )


@bp.post("/api/reports")
def api_upload_report():
    """考点报送某卷型各题各选项人数 CSV；整表替换；成功即发布新版本。"""
    site = (request.form.get("site") or "").strip()
    paper_type = (request.form.get("paper_type") or "").strip()
    f = request.files.get("file")
    errors = []
    if not site:
        errors.append("缺少考点 site")
    if not paper_type:
        errors.append("缺少卷型 paper_type")
    if f is None or not f.filename:
        errors.append("缺少报送文件 file")
    if errors:
        return jsonify(ok=False, errors=errors), 400
    try:
        rows = logic.parse_report_csv(f)
    except logic.ValidationError as e:
        return jsonify(ok=False, errors=e.errors), 400

    fault = bool(current_app.config.get("QUESTION_RECORD_WRITE_FAULT", False))
    with _paper_lock(paper_type):
        conn = get_db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            rid, _mvid = logic.submit_report(conn, site, paper_type, rows, f.filename)
            conn.commit()
        except logic.ValidationError as e:
            conn.rollback()  # 整笔退回：不改对照、不改统计、不发布版本
            return jsonify(ok=False, errors=e.errors), 400
        except Exception:
            conn.rollback()
            raise
        _mvid, contrib, warnings = logic.compute_contribution(conn, paper_type)
        conn.execute("BEGIN IMMEDIATE")
        try:
            vid = logic.store_state_and_publish(
                conn, paper_type, _mvid, contrib, warnings,
                "submission",
                {
                    "site": site,
                    "paper_type": paper_type,
                    "report_id": rid,
                    "filename": f.filename,
                },
                fault_question_records=fault,
            )
            conn.commit()
        except logic.QuestionRecordWriteError as e:
            conn.rollback()
            return jsonify(
                ok=False,
                errors=[str(e), "查询记录写入失败：本次新版不生效，仍可查询上一版"],
            ), 500
        except Exception:
            conn.rollback()
            raise
    return jsonify(ok=True, report_id=rid, version_id=vid, warnings=warnings)
