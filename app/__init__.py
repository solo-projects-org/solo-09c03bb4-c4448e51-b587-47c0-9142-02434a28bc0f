"""统考选项作答汇总平台：Flask 应用工厂。"""
import os

from flask import Flask


def _env_flag(name, default=False):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get(
            "APP_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "app.db")
        ),
        # 仅用于演示/测试“更换对照后重算期间，其他卷型补报可先发布”：人为拉长换表重算耗时。
        MAPPING_RECOMPUTE_DELAY_SECONDS=float(os.environ.get("MAPPING_RECOMPUTE_DELAY_SECONDS", "0")),
        # 演示/测试“题级查询记录写入失败 -> 本次新版整体不生效、仍可查上一版”的故障开关。
        QUESTION_RECORD_WRITE_FAULT=_env_flag("QUESTION_RECORD_WRITE_FAULT", False),
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    from . import db, logic, routes  # noqa: E402

    db.init_app(app)
    with app.app_context():
        db.init_schema()
        # 旧库直接升级：为历史版本按其原版 CSV 快照补建题级查询记录与卷型清单。
        logic.backfill_version_records(db.get_db())
    app.register_blueprint(routes.bp)
    return app
