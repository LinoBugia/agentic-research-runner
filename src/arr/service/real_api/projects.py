"""Projects area of `RealApi` (W4c-06, docs/11 §3.4, §3.5): the CLAUDE.md with arr's blocks,
skills per project and opening the project folder in VS Code or the Finder.

- **CLAUDE.md** is read and saved like a skill file: version = hash of the content, `conflict`
  when it changed outside, written atomically next to it, UTF-8 only, at most 256 KB, never
  through a link (a `CLAUDE.md` that is a link is refused).
- **„Bewusst aus“** lives in `project.yaml` (`context_blocks_off`), separate from the text.
  Switching writes `project.yaml` first and the CLAUDE.md second; if the second step fails, the
  first is put back, so the two never disagree half way.
- **Skills** go to `project.yaml` (`skills: all` or a list), then the links under
  `.claude/skills/` are set again (`link_user_skills`: only links that arr owns change).
- **Opening** starts `/usr/bin/open` with an argument list and an absolute path that arr takes
  from the project name, never from the request; no shell, a time limit, off the event loop,
  output discarded. The starter can be replaced (`FolderOpener.run`), tests never start a
  program.
"""

import asyncio
import contextlib
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from arr.errors import ArrError
from arr.models import ProjectSettings
from arr.project_context import (
    BLOCK_KINDS,
    BLOCKS,
    block_changed,
    context_issues,
    has_block,
    insert_block,
    remove_block,
)
from arr.service.api_models import (
    ApiException,
    ContextBlock,
    ContextIssue,
    ErrorCode,
    OpenFolderResult,
    ProjectContext,
    ProjectSkill,
    ProjectSkills,
    SaveProjectContextRequest,
    SetContextBlockRequest,
    SetProjectSkillsRequest,
    SkillKind,
)
from arr.service.real_api.base import ServiceState, not_found
from arr.service.real_api.skill_files import version_of
from arr.skills import (
    ARR_SKILL,
    MAX_SKILL_FILE_BYTES,
    SkillAudience,
    discover_skills,
    link_user_skills,
    skills_for_user_agent,
)
from arr.workfolder import (
    PROJECT_SETTINGS_FILE,
    load_project_settings,
    os_reason,
    update_project_settings,
)

CLAUDE = "CLAUDE.md"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
"""Names of existing project folders arr accepts here (always with `fullmatch`): letters of
either case (Entscheidung 27), digits, `-` and `_`; no `/`, `.`, leading `-` or control
characters. New projects keep the stricter `api_models.SLUG`."""
NAME_HINT = (
    "Den Ordnernamen „{name}“ nimmt arr nicht. Benenne den Ordner unter projects/ um: nur "
    "Buchstaben ohne Umlaute, Ziffern, - und _, am Anfang ein Buchstabe oder eine Ziffer, "
    "höchstens 64 Zeichen."
)
OPEN_TIMEOUT_S = 15.0

Runner = Callable[[Sequence[str]], None]


def _invalid(message: str, field: str | None = None) -> ApiException:
    return ApiException.of(ErrorCode.INVALID, message, field=field)


def _from_arr(exc: ArrError) -> ApiException:
    return _invalid(exc.message)


# --- opening a folder -----------------------------------------------------------------------


def _start(argv: Sequence[str]) -> None:
    """Start a program and wait for it (`open` returns once the app has the folder)."""
    subprocess.run(  # noqa: S603 - fixed program, argument list, path from arr
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=OPEN_TIMEOUT_S,
        check=True,
        env={"PATH": "/usr/bin:/bin"},
    )


class FolderOpener:
    """Opens a folder in the Finder or in VS Code. `run` is the starter (replace it in tests)."""

    APPS = {
        "finder": ("im Finder", ["-R"]),  # show it in the Finder: never starts a program
        "vscode": ("in VS Code", ["-a", "Visual Studio Code"]),
    }

    def __init__(self, run: Runner | None = None, *, platform: str | None = None) -> None:
        self.run: Runner | None = run  # None: the real starter `_start`, looked up per call
        self.platform = platform or sys.platform

    @staticmethod
    def argv(app: str, folder: Path) -> list[str]:
        """The exact argument list: `/usr/bin/open -R <path>` (Finder: shows the folder, so a
        folder that is an app bundle is never started) or `/usr/bin/open -a "Visual Studio Code"
        <path>`; the path is absolute."""
        return ["/usr/bin/open", *FolderOpener.APPS[app][1], str(folder)]

    async def open(self, app: str, folder: Path) -> OpenFolderResult:
        label = self.APPS[app][0]  # `folder` is absolute (`ProjectsArea.folder`)
        if self.platform != "darwin":
            return OpenFolderResult(
                path=str(folder),
                opened=False,
                message=f"Ordner {label} öffnen geht nur auf macOS. Pfad: {folder}",
            )
        try:
            await asyncio.to_thread(self.run or _start, self.argv(app, folder))
        except (OSError, subprocess.SubprocessError):
            hint = (
                "Ist VS Code installiert? Installiere es oder öffne den Ordner von Hand."
                if app == "vscode"
                else "Öffne den Ordner von Hand."
            )
            return OpenFolderResult(
                path=str(folder),
                opened=False,
                message=f"Der Ordner ließ sich nicht {label} öffnen. {hint} Pfad: {folder}",
            )
        return OpenFolderResult(
            path=str(folder),
            opened=True,
            message=f"{label[0].upper()}{label[1:]} geöffnet: {folder}",
        )


# --- reading and writing the CLAUDE.md, never through a link --------------------------------


def _open_dir(folder: Path) -> int:
    return os.open(folder, os.O_RDONLY | os.O_DIRECTORY)


def _read(dfd: int) -> tuple[bytes, int] | None:
    """Content and mode of `CLAUDE.md` in the folder, None if missing; refuses links."""
    try:
        info = os.stat(CLAUDE, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise _invalid(
            "Die CLAUDE.md ist ein Verweis auf eine andere Datei; arr schreibt nicht durch "
            "Verweise. Ersetze ihn durch eine echte Datei."
        )
    if not stat.S_ISREG(info.st_mode):
        raise _invalid("Die CLAUDE.md ist keine normale Datei. Benenne sie um und lege sie neu an.")
    if info.st_size > MAX_SKILL_FILE_BYTES:
        raise _invalid(
            f"Die CLAUDE.md ist größer als {MAX_SKILL_FILE_BYTES // 1024} KB; arr zeigt und "
            "bearbeitet sie nicht. Kürze sie im Editor deiner Wahl."
        )
    fd = os.open(CLAUDE, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dfd)
    try:
        chunks = []
        while chunk := os.read(fd, 65536):
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks), stat.S_IMODE(info.st_mode)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid(
            "Die CLAUDE.md ist nicht in UTF-8 gespeichert. Speichere sie in deinem Editor als "
            "UTF-8, dann zeigt arr sie."
        ) from None


def _encode(text: str) -> bytes:
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("Der Text enthält Zeichen, die kein UTF-8 sind.", "content") from None
    if len(data) > MAX_SKILL_FILE_BYTES or "\x00" in text:
        raise _invalid(
            f"Die CLAUDE.md wäre zu groß oder ist kein Text (höchstens "
            f"{MAX_SKILL_FILE_BYTES // 1024} KB).",
            "content",
        )
    return data


def _changed_outside(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.CONFLICT,
        "CLAUDE.md wurde außerhalb geändert. arr hat nichts überschrieben. Lade die Datei neu, "
        "bevor du speicherst.",
    )


def _write(folder: Path, name: str, data: bytes, version: str) -> None:
    """Replace `CLAUDE.md` atomically if it still has `version`; keeps its mode."""
    dfd = _open_dir(folder)
    temp = f".{CLAUDE}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        current = _read(dfd)
        if current is None:
            raise ApiException.of(
                ErrorCode.CONFLICT,
                "CLAUDE.md wurde außerhalb gelöscht. „Reparieren“ legt sie neu an.",
            )
        if version_of(current[0]) != version:
            raise _changed_outside(name)
        if not os.access(CLAUDE, os.W_OK, dir_fd=dfd, follow_symlinks=False):
            raise _invalid(
                "Die CLAUDE.md ist schreibgeschützt, deshalb ändert arr sie nicht. Hebe den "
                "Schreibschutz auf und versuche es erneut."
            )
        fd = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, current[1], dir_fd=dfd
        )
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        again = _read(dfd)
        if again is None or version_of(again[0]) != version:
            raise _changed_outside(name)
        os.rename(temp, CLAUDE, src_dir_fd=dfd, dst_dir_fd=dfd)
    except OSError as exc:
        raise _invalid(
            f"Die CLAUDE.md ließ sich nicht speichern ({os_reason(exc)}). Prüfe die Rechte des "
            "Ordners."
        ) from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dfd)
        os.close(dfd)


class ProjectsArea:
    """CLAUDE.md, skills and folder opening of the projects (W4c-06)."""

    def __init__(self, state: ServiceState, opener: FolderOpener | None = None) -> None:
        self.state = state
        self.opener = opener or FolderOpener()

    # -- the folder, always from arr -----------------------------------------------------------

    def folder(self, name: str) -> Path:
        """The project folder for `name`: a checked name that is, character for character, an
        entry of `projects/` of the workfolder and a directory. Never a path from the request;
        on a file system that ignores case, `demo-a` never opens `Demo-A` under a second
        name."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise _invalid(NAME_HINT.format(name=name), "name")
        projects = self.state.workfolder / "projects"
        try:
            exact = name in os.listdir(projects)
        except OSError:
            exact = False
        folder = projects / name
        if not exact or not folder.is_dir():
            raise not_found("Projekt", name)
        return folder.absolute()

    def _settings(self, folder: Path) -> ProjectSettings:
        try:
            return load_project_settings(folder)
        except ArrError as exc:
            raise _invalid(
                f"Die {PROJECT_SETTINGS_FILE} ist ungültig: {exc.message} Korrigiere sie im "
                "Editor deiner Wahl."
            ) from None

    # -- CLAUDE.md ---------------------------------------------------------------------------

    def _context(self, name: str, folder: Path) -> ProjectContext:
        dfd = _open_dir(folder)
        try:
            current = _read(dfd)
        finally:
            os.close(dfd)
        path = str(folder / CLAUDE)
        if current is None:
            return ProjectContext(
                project=name, path=path, content="", version="", size=0, missing=True
            )
        text = _decode(current[0])
        return ProjectContext(
            project=name,
            path=path,
            content=text,
            version=version_of(current[0]),
            size=len(current[0]),
            blocks=[
                ContextBlock(
                    kind=b.kind,
                    title=b.title,
                    description=b.description,
                    off_hint=b.off_hint,
                    present=has_block(text, b.kind),
                    changed=block_changed(text, b.kind),
                )
                for b in BLOCK_KINDS
            ],
            issues=[
                ContextIssue(kind=i.kind, line=i.line, message=i.message)
                for i in context_issues(text)
            ],
        )

    async def get_project_context(self, name: str) -> ProjectContext:
        folder = self.folder(name)
        return await asyncio.to_thread(self._context, name, folder)

    def _save(self, name: str, request: SaveProjectContextRequest) -> ProjectContext:
        folder = self.folder(name)
        _write(folder, name, _encode(request.content), request.version)
        return self._context(name, folder)

    async def save_project_context(
        self, name: str, request: SaveProjectContextRequest
    ) -> ProjectContext:
        return await asyncio.to_thread(self._save, name, request)

    def _switch(self, name: str, kind: str, request: SetContextBlockRequest) -> ProjectContext:
        if kind not in BLOCKS:
            raise _invalid(f"Einen Abschnitt „{kind}“ kennt arr nicht.")
        folder = self.folder(name)
        settings = self._settings(folder)
        ctx = self._context(name, folder)
        if ctx.missing:
            raise ApiException.of(
                ErrorCode.CONFLICT, "Die CLAUDE.md fehlt. „Reparieren“ legt sie aus der Vorlage an."
            )
        if ctx.version != request.version:
            raise _changed_outside(name)
        try:
            text = (insert_block if request.present else remove_block)(ctx.content, kind)
        except ArrError as exc:  # a lone mark: a sentence at the checkbox, nothing written
            raise _invalid(
                f"{exc.message} Erst dann lässt sich der Abschnitt ein- oder ausschalten."
            ) from None
        data = _encode(text)  # too large or not text: refused before anything is written
        before = list(settings.context_blocks_off)
        after = [k for k in before if k != kind] + ([] if request.present else [kind])
        # 1. project.yaml, 2. CLAUDE.md; if 2 fails, 1 is put back
        if after != before:
            self._write_off(folder, after)
        try:
            if text != ctx.content:
                _write(folder, name, data, ctx.version)
        except ApiException:
            if after != before:
                with contextlib.suppress(ApiException):
                    self._write_off(folder, before)
            raise
        return self._context(name, folder)

    def _write_off(self, folder: Path, kinds: list[str]) -> None:
        def edit(data: Any) -> None:
            if kinds:
                data["context_blocks_off"] = list(kinds)
            elif "context_blocks_off" in data:
                del data["context_blocks_off"]

        try:
            update_project_settings(folder, edit)
        except ArrError as exc:
            raise _from_arr(exc) from None

    async def set_project_block(
        self, name: str, kind: str, request: SetContextBlockRequest
    ) -> ProjectContext:
        return await asyncio.to_thread(self._switch, name, kind, request)

    # -- skills ------------------------------------------------------------------------------

    def _skills(self, name: str) -> ProjectSkills:
        folder = self.folder(name)
        settings = self._settings(folder)
        catalog = discover_skills(self.state.workfolder / "skills")
        offered = sorted(
            (s for s in catalog.skills.values() if s.for_user_agent),
            key=lambda s: (s.name != ARR_SKILL, s.name),
        )
        chosen = set(settings.skills) if settings.skills != "all" else set()
        rows = []
        for skill in offered:
            if skill.name == ARR_SKILL:
                active, locked, reason = True, True, "Pflicht: Über diesen Skill arbeitet "
                reason += "Claude Code mit arr."
            elif settings.skills == "all":
                active, locked, reason = True, True, "„Alle Skills“ ist gewählt."
            else:
                active, locked, reason = skill.name in chosen, False, None
            kind = (
                SkillKind.GROUP
                if skill.is_group
                else SkillKind.USER_AGENT
                if skill.audience is SkillAudience.USER
                else SkillKind.TOOL
            )
            rows.append(
                ProjectSkill(
                    name=skill.name,
                    kind=kind,
                    description=skill.description,
                    active=active,
                    locked=locked,
                    reason=reason,
                )
            )
        hidden = sorted(s.name for s in catalog.skills.values() if not s.for_user_agent)
        mode = "all" if settings.skills == "all" else "list"
        return ProjectSkills(project=name, mode=mode, skills=rows, hidden=hidden)

    async def get_project_skills(self, name: str) -> ProjectSkills:
        return await asyncio.to_thread(self._skills, name)

    def _set_skills(self, name: str, request: SetProjectSkillsRequest) -> ProjectSkills:
        folder = self.folder(name)
        self._settings(folder)  # an invalid project.yaml is not overwritten
        catalog = discover_skills(self.state.workfolder / "skills")
        names: list[str] = []
        if request.mode == "list":
            for skill_name in dict.fromkeys(request.skills):
                skill = catalog.skills.get(skill_name)
                if skill is None:
                    raise _invalid(f"Einen Skill „{skill_name}“ gibt es im Workfolder nicht.")
                if not skill.for_user_agent:
                    raise _invalid(
                        f"Der Skill „{skill_name}“ ist nur für Research-Agenten gedacht und kann "
                        "Claude Code nicht angeboten werden."
                    )
                names.append(skill_name)
            if ARR_SKILL in catalog.skills and ARR_SKILL not in names:
                names.insert(0, ARR_SKILL)

        def edit(data: Any) -> None:
            data["skills"] = "all" if request.mode == "all" else names

        try:
            settings = update_project_settings(folder, edit)
            link_user_skills(
                folder, self.state.workfolder / "skills", skills_for_user_agent(catalog, settings)
            )
        except ArrError as exc:
            raise _from_arr(exc) from None
        except OSError as exc:
            raise _invalid(
                f"Die Verweise unter .claude/skills/ ließen sich nicht setzen ({os_reason(exc)}). "
                "Prüfe die Rechte des Ordners; „Reparieren“ versucht es erneut."
            ) from None
        return self._skills(name)

    async def set_project_skills(
        self, name: str, request: SetProjectSkillsRequest
    ) -> ProjectSkills:
        return await asyncio.to_thread(self._set_skills, name, request)

    # -- opening -----------------------------------------------------------------------------

    async def open_project_in_vscode(self, name: str) -> OpenFolderResult:
        return await self.opener.open("vscode", self.folder(name))

    async def open_project_folder(self, name: str) -> OpenFolderResult:
        return await self.opener.open("finder", self.folder(name))
