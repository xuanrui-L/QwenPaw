# -*- coding: utf-8 -*-
"""hot_clone_run resolves the imported skill instead of a vendored path."""

from __future__ import annotations

import pytest

from models import config
from schemas.skills import SkillEntry
from services import hot_clone_runner
from services.media_files import user_skills
from services.project_files.agent_tools import (
    AgentProjectTools,
    AgentProjectToolContext,
)
from services.project_files.models import Project
from services.project_files.store import ProjectStore
from services.runtime_files.models import ChangeOrigin

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reset_caches():
    yield
    config._clear_skills_config_cache()


def _prepare(tmp_path, monkeypatch):
    data_root = tmp_path / "creator-data"
    (data_root / "config").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CREATOR_DATA_ROOT", str(data_root))
    monkeypatch.delenv("CREATOR_SKILLS_CONFIG_PATH", raising=False)
    config._clear_skills_config_cache()
    return data_root


def _install_skill_with_scripts(data_root):
    directory = data_root / "skills" / hot_clone_runner.SKILL_NAME
    (directory / "scripts").mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {hot_clone_runner.SKILL_NAME}\ndescription: d\n---\n",
        encoding="utf-8",
    )
    for script in hot_clone_runner.SCRIPTS.values():
        (directory / "scripts" / script).write_text("print(1)\n")
    user_skills.save_user_skill(
        hot_clone_runner.SKILL_NAME,
        (directory / "SKILL.md").read_text(encoding="utf-8"),
        overwrite=True,
    )
    return directory


def test_missing_skill_reports_import_guidance(tmp_path, monkeypatch) -> None:
    _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(
        hot_clone_runner,
        "_BUNDLED_SKILL_DIR",
        tmp_path / "absent",
    )
    assert hot_clone_runner.skill_dir() is None
    result = hot_clone_runner.run_hot_clone("sample", {})
    assert result["ok"] is False
    assert "导入" in result["error"]


def test_imported_skill_is_resolved_and_used(tmp_path, monkeypatch) -> None:
    data_root = _prepare(tmp_path, monkeypatch)
    directory = _install_skill_with_scripts(data_root)
    assert hot_clone_runner.skill_dir() == directory
    argv = hot_clone_runner.build_argv("sample", {"video": "v.mp4"}, directory)
    assert argv[1] == str(directory / "scripts" / "sample_frames.py")


def test_doc_only_import_does_not_resolve(tmp_path, monkeypatch) -> None:
    data_root = _prepare(tmp_path, monkeypatch)
    user_skills.save_user_skill(
        hot_clone_runner.SKILL_NAME,
        f"---\nname: {hot_clone_runner.SKILL_NAME}\ndescription: d\n---\n",
    )
    monkeypatch.setattr(
        hot_clone_runner,
        "_BUNDLED_SKILL_DIR",
        tmp_path / "absent",
    )
    assert hot_clone_runner.skill_dir() is None
    assert (data_root / "skills" / hot_clone_runner.SKILL_NAME).is_dir()


def test_disabled_skill_reports_enable_guidance(tmp_path, monkeypatch) -> None:
    data_root = _prepare(tmp_path, monkeypatch)
    _install_skill_with_scripts(data_root)
    user_skills.set_user_skill_enabled(hot_clone_runner.SKILL_NAME, False)
    monkeypatch.setattr(
        hot_clone_runner,
        "_BUNDLED_SKILL_DIR",
        tmp_path / "absent",
    )
    status, path = hot_clone_runner.resolve_skill()
    assert (status, path) == (hot_clone_runner.SKILL_STATUS_DISABLED, None)
    result = hot_clone_runner.run_hot_clone("sample", {})
    assert "启用" in result["error"]


def test_skill_outside_managed_root_is_refused(tmp_path, monkeypatch) -> None:
    """A hand-edited config entry may point anywhere; execution must not."""
    _prepare(tmp_path, monkeypatch)
    outside = tmp_path / "elsewhere" / hot_clone_runner.SKILL_NAME
    (outside / "scripts").mkdir(parents=True)
    for script in hot_clone_runner.SCRIPTS.values():
        (outside / "scripts" / script).write_text("print(1)\n")
    config.write_skills_config(
        [
            SkillEntry(
                name=hot_clone_runner.SKILL_NAME,
                path=str(outside),
                enabled=True,
            ),
        ],
    )
    monkeypatch.setattr(
        hot_clone_runner,
        "_BUNDLED_SKILL_DIR",
        tmp_path / "absent",
    )
    status, path = hot_clone_runner.resolve_skill()
    assert (status, path) == (hot_clone_runner.SKILL_STATUS_OUTSIDE, None)
    result = hot_clone_runner.run_hot_clone("sample", {})
    assert "托管" in result["error"]


def test_second_sample_with_different_sheets_still_imports(
    tmp_path,
    monkeypatch,
) -> None:
    data_root = _prepare(tmp_path, monkeypatch)
    store = ProjectStore(data_root)
    store.create(Project.new(project_id="project-hc", name="hc"))
    tools = AgentProjectTools(
        store,
        context=AgentProjectToolContext(origin=ChangeOrigin.RUNTIME_TASK),
    )
    ids = []
    for tag in (1, 2):
        sheet = data_root / f"sheet-{tag}.jpg"
        sheet.write_bytes(b"\xff\xd8" + bytes([tag]) * 900 + b"\xff\xd9")
        refs = tools.import_reference_frames("project-hc", [str(sheet)])
        assert len(refs) == 1
        ids.append(refs[0]["sourceId"])
    assert ids[0] != ids[1]
