"""Runs the render code against a stand-in for FL's executable."""

import plistlib
import sys

import pytest

from ai_fl.fl import bridge, render
from ai_fl.fl.bridge import Bridge, FLError

FAKE = f"""#!{sys.executable}
import pathlib, sys, time
flag, project, kind = sys.argv[1:]
assert (flag, kind) == ("-R", "-Ewav") and " " not in project
project = pathlib.Path(project)
output = project.with_suffix(".wav")
text = project.read_text()
if text == "hangs":
    time.sleep(60)
if text == "crashes":
    sys.exit(3)
if text != "refused":
    samples = sorted(p.name for p in project.parent.iterdir() if p.suffix == ".wav")
    output.write_text(text + " with " + ", ".join(samples))
(project.parent / "Backup").mkdir()
if text == "stays open":
    time.sleep(60)
"""


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for name, version in (("FL Studio 21", "21.2.3"), ("FL Studio 2026", "26.1.3")):
        contents = tmp_path / f"{name}.app" / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        info = {"CFBundleExecutable": "FL", "CFBundleShortVersionString": version}
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        (contents / "MacOS/FL").write_text(FAKE)
        (contents / "MacOS/FL").chmod(0o755)
    monkeypatch.setenv("FL_STUDIO_APP", str(tmp_path / "FL Studio 2026.app"))
    monkeypatch.setattr(render, "WORK", tmp_path / "work")
    monkeypatch.setattr(render, "OUTPUT", tmp_path / "rendered")
    monkeypatch.setattr(render, "POLL", 0.02)
    folder = tmp_path / "My Songs"
    (folder / "Backup").mkdir(parents=True)
    (folder / "kick 1.wav").write_text("a sample")
    (folder / "project.wav").write_text("an older bounce")

    def project(text):
        (folder / "Song 1.flp").write_text(text)
        return folder / "Song 1.flp"

    return project


def snapshot(folder):
    return {p: p.read_text() if p.is_file() else None for p in folder.rglob("*")}


def test_render_leaves_the_project_folder_alone(studio):
    project = studio("music")
    before = snapshot(project.parent)
    output = render.render(project, 10)
    assert output.parent == render.OUTPUT and output.name.startswith("Song 1 ")
    assert output.read_text() == "music with kick 1.wav"
    assert snapshot(project.parent) == before
    assert not render.WORK.exists()


@pytest.mark.parametrize(
    ("text", "message"),
    [("hangs", "did not finish"), ("crashes", "code 3"), ("refused", "without rendering")],
)
def test_failures_are_reported_and_cleaned_up(studio, text, message):
    project = studio(text)
    before = snapshot(project.parent)
    with pytest.raises(FLError, match=message):
        render.render(project, 1.5)
    assert snapshot(project.parent) == before
    assert not render.WORK.exists() and not render.OUTPUT.exists()


def test_fl_that_stays_open_after_rendering_is_closed(studio, monkeypatch):
    monkeypatch.setattr(render, "IDLE_AFTER_WRITING", 0.3)
    assert render.render(studio("stays open"), 20).read_text().startswith("stays open")


def test_only_projects_are_rendered(studio, tmp_path):
    with pytest.raises(FLError, match="not an FL Studio project"):
        render.render(tmp_path / "missing.flp", 1)
    with pytest.raises(FLError, match="not an FL Studio project"):
        render.render(studio("music").parent / "kick 1.wav", 1)


def test_the_newest_fl_is_used(studio, tmp_path, monkeypatch):
    monkeypatch.delenv("FL_STUDIO_APP")
    monkeypatch.setattr(render.Path, "glob", lambda self, pattern: iter(sorted(tmp_path.iterdir())))
    assert render.executable().parts[-4] == "FL Studio 2026.app"


def test_rendering_waits_for_other_sessions(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "STATE", tmp_path)
    ours = Bridge()
    with ours.exclusive():
        with pytest.raises(FLError, match="another session"), Bridge().exclusive():
            pass
    with Bridge().exclusive():
        pass
