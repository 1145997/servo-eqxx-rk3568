"""Persistent Blockly projects and generated code served by the board."""

from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

PROJECT_API = "/api/projects"
DOCUMENT_LIMIT = 1_000_000
REQUEST_LIMIT = 3_200_000
PROJECT_ID = re.compile("[0-9a-f]{32}")
EXAMPLE_ID = "example-bounce"
EXAMPLE_NAME = "bounce-joystick-vision"


class ProjectError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def summary(record):
    return {key: record[key] for key in ("id", "revision", "name", "updated_at", "example")}


class ProjectLibrary:
    def __init__(self, directory, examples):
        self.directory = directory
        self.examples = examples
        self.lock = Lock()

    def example(self):
        project_path = self.examples / (EXAMPLE_NAME + ".servo-blockly.json")
        if not project_path.is_file():
            raise ProjectError("该示例工程不存在。", 404)
        project = json.loads(project_path.read_text(encoding="utf-8"))
        code_path = self.examples / (EXAMPLE_NAME + ".js")
        return {"id": EXAMPLE_ID, "revision": None, "name": project["name"], "updated_at": None,
                "example": True, "project": project,
                "code": code_path.read_text(encoding="utf-8") if code_path.is_file() else None}

    def path(self, project_id):
        if not PROJECT_ID.fullmatch(project_id):
            raise ProjectError("工程不存在。", 404)
        return self.directory / (project_id + ".json")

    def get(self, project_id):
        if project_id == EXAMPLE_ID:
            return self.example()
        try:
            return json.loads(self.path(project_id).read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ProjectError("工程不存在。", 404) from error

    def list(self):
        projects = []
        for path in self.directory.glob("*.json"):
            if not PROJECT_ID.fullmatch(path.stem):
                continue
            try:
                entry = summary(self.get(path.stem))
                if entry["id"] == path.stem and isinstance(entry["updated_at"], str):
                    projects.append(entry)
            except (ProjectError, ValueError, KeyError, TypeError):
                # A damaged file must not hide the rest of the project library.
                continue
        projects.sort(key=lambda record: record["updated_at"], reverse=True)
        try:
            projects.append(summary(self.example()))
        except ProjectError as error:
            if error.status != 404:
                raise
        return projects

    def save(self, project_id, payload):
        project, code = payload.get("project"), payload.get("code")
        if (not isinstance(project, dict) or project.get("format") != "servo-blockly"
                or type(project.get("version")) is not int or project["version"] != 1
                or not isinstance(project.get("workspace"), dict)):
            raise ProjectError("这是不支持的 Blockly 工程格式。")
        name = project.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ProjectError("工程名需要 1 到 80 个字符。")
        if code is not None and not isinstance(code, str):
            raise ProjectError("JavaScript 内容格式无效。")
        project = {"format": "servo-blockly", "version": 1, "name": name.strip(), "workspace": project["workspace"]}
        if len(encode(project)) > DOCUMENT_LIMIT or (code is not None and len(code.encode("utf-8")) > DOCUMENT_LIMIT):
            raise ProjectError("工程或 JavaScript 超过 1 MB。", 413)
        if project_id == EXAMPLE_ID:
            raise ProjectError("请将内置示例保存为自己的工程。", 409)

        with self.lock:
            if project_id is not None:
                existing = self.get(project_id)
                if payload.get("revision") != existing["revision"]:
                    raise ProjectError("另一页面已更新这个工程。请重新打开，或另存为新工程。", 409)
            else:
                project_id = uuid4().hex
            record = {"id": project_id, "revision": uuid4().hex, "name": project["name"],
                      "updated_at": datetime.now(timezone.utc).isoformat(), "example": False,
                      "project": project, "code": code}
            self.directory.mkdir(parents=True, exist_ok=True)
            pending = None
            try:
                with NamedTemporaryFile(dir=self.directory, delete=False) as temp:
                    pending = Path(temp.name)
                    temp.write(encode(record))
                    temp.flush()
                    os.fsync(temp.fileno())
                pending.replace(self.path(project_id))
            finally:
                if pending is not None:
                    pending.unlink(missing_ok=True)
            return summary(record)
