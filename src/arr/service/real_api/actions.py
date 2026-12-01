"""Area `actions`: the actions of the workfolder for the page „Actions“ (research-docs/11
§3.1, §3.5): list, read, save and create `actions/<name>.md`, and the start actions.

The files are read and checked by `arr.actions` (one reader for the service and the mock).
Writing is done like a skill file: the version is a hash of the content, a file changed
outside is never overwritten (`conflict`), the new text goes to a hidden file first and is then
renamed, only UTF-8, limited in size, and no link is followed, also not `actions/` itself. The
path of an action always comes from the workfolder and the checked name, never from text of
the request. Starting an action is the next step: `list_input_sources` and
`preview_action_start` stay locked here.
"""

import asyncio
import contextlib
import errno
import hashlib
import os
import secrets
import stat
from pathlib import Path

from arr.actions import (
    ACTIONS_DIR,
    MAX_ACTION_BYTES,
    SUFFIX,
    ActionDraft,
    ActionFileError,
    check_description,
    check_name,
    create_new_file,
    decode_action,
    discover_actions,
    entry_named,
    install_start_actions,
    new_action_text,
    open_actions_dir,
    read_action,
    read_action_bytes,
    start_actions_message,
)
from arr.service.api_models import (
    Action,
    ActionChangeResult,
    ActionFile,
    ActionInfo,
    ActionIssue,
    ActionSubmission,
    ApiException,
    CreateActionRequest,
    ErrorCode,
    InputKind,
    SaveActionFileRequest,
    SaveActionFileResult,
    Severity,
    StartActionsResult,
)
from arr.skills import discover_skills
from arr.workfolder import os_reason

START_LATER = "Der Start von Actions folgt im nächsten Schritt."
MAX_LISTED = 500
"""The page shows at most this many actions; the service reads one more to know there are."""


def version_of(data: bytes) -> str:
    """Version of a file as the editor knows it: a hash of the content."""
    return hashlib.sha256(data).hexdigest()[:16]


def action_info(draft: ActionDraft) -> ActionInfo:
    """The API model of a draft (`arr.actions`): hints become warnings, the action is valid as
    long as every problem is a hint."""
    sub = draft.submission
    return ActionInfo(
        name=draft.name,
        description=draft.description,
        submission=ActionSubmission(format=sub.format, name=sub.name, choices=list(sub.choices))
        if sub is not None
        else None,
        inputs=[InputKind(kind) for kind in draft.inputs],
        skills=list(draft.skills),
        turns=draft.turns,
        task=draft.task,
        skills_unusable=list(draft.skills_unusable),
        issues=[
            ActionIssue(
                line=p.line,
                message=p.message,
                field=p.field,
                severity=Severity.WARNING if p.hint else Severity.ERROR,
            )
            for p in draft.problems
        ],
        valid=draft.action is not None,
        size=draft.size,
    )


def _invalid(message: str, field: str = "name") -> ApiException:
    return ApiException.of(ErrorCode.INVALID, message, field=field)


def _checked_name(name: str) -> str:
    problem = check_name(name)
    if problem is not None:
        raise _invalid(problem)
    return name


def _not_found(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.NOT_FOUND,
        f"Die Action „{name}“ gibt es nicht. Wähle eine aus der Liste.",
        action=Action(label="Zu den Actions", url="/actions"),
    )


def _refused(exc: ActionFileError) -> ApiException:
    return ApiException.of(ErrorCode.NOT_ALLOWED, exc.message)


def _changed_outside(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.CONFLICT,
        f"{name}{SUFFIX} wurde außerhalb geändert. arr hat nichts überschrieben. Lade die Datei "
        "neu, bevor du speicherst.",
        action=Action(label="Neu laden", url=f"/actions/{name}?tab=datei"),
    )


def _encode(name: str, text: str) -> bytes:
    no_text = f"{name}{SUFFIX}: Der Text enthält Zeichen, die in keiner Textdatei stehen."
    if "\x00" in text:
        raise _invalid(no_text, "content")
    try:
        data = text.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise _invalid(no_text, "content") from None
    if len(data) > MAX_ACTION_BYTES:
        raise _invalid(
            f"{name}{SUFFIX} wäre zu groß ({len(data) // 1024} KB, höchstens "
            f"{MAX_ACTION_BYTES // 1024} KB). Kürze den Auftrag.",
            "content",
        )
    return data


def _os_failed(name: str, exc: OSError, what: str = "speichern") -> ApiException:
    reason = (
        "an ihrer Stelle steht ein Ordner" if isinstance(exc, IsADirectoryError) else os_reason(exc)
    )
    done = " arr hat nichts geändert." if what == "speichern" else ""
    return ApiException.of(
        ErrorCode.NOT_ALLOWED,
        f"{name}{SUFFIX} ließ sich nicht {what} ({reason}).{done} Prüfe den Ordner "
        f"{ACTIONS_DIR} und versuche es erneut.",
    )


class ActionsArea:
    """Actions of the workfolder for the `ApiClient` methods of `RealApi`."""

    def __init__(self, state: object) -> None:
        self.state = state

    @property
    def workfolder(self) -> Path:
        return self.state.workfolder  # type: ignore[attr-defined, no-any-return]

    def _catalog(self):  # noqa: ANN202 - SkillCatalog
        return discover_skills(self.workfolder / "skills")

    # -- reading -------------------------------------------------------------------------------

    def _list(self) -> list[ActionInfo]:
        try:
            drafts = discover_actions(self.workfolder, self._catalog(), limit=MAX_LISTED + 1)
        except ActionFileError as exc:
            raise ApiException.of(ErrorCode.UNAVAILABLE, exc.message) from None
        except OSError as exc:
            raise ApiException.of(
                ErrorCode.UNAVAILABLE,
                f"Der Ordner {ACTIONS_DIR} ist nicht lesbar ({os_reason(exc)}).",
            ) from None
        return [action_info(draft) for draft in drafts]

    def _one(self, name: str) -> ActionInfo:
        _checked_name(name)
        try:
            return action_info(read_action(self.workfolder, name, self._catalog()))
        except FileNotFoundError:
            raise _not_found(name) from None
        except ActionFileError as exc:
            raise _refused(exc) from None

    def _file(self, name: str) -> ActionFile:
        _checked_name(name)
        try:
            folder = open_actions_dir(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        if folder is None:
            raise _not_found(name)
        try:
            data = read_action_bytes(folder, name)
            text = decode_action(name, data)
        except FileNotFoundError:
            raise _not_found(name) from None
        except ActionFileError as exc:
            raise _refused(exc) from None
        except OSError as exc:
            raise _os_failed(name, exc, "lesen") from None
        finally:
            os.close(folder)
        return ActionFile(name=name, content=text, size=len(data), version=version_of(data))

    # -- writing -------------------------------------------------------------------------------

    def _save(self, name: str, request: SaveActionFileRequest) -> SaveActionFileResult:
        _checked_name(name)
        data = _encode(name, request.content)
        file = name + SUFFIX
        try:
            folder = open_actions_dir(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        if folder is None:
            raise _not_found(name)
        try:
            current = self._current(folder, name)
            if current is None:
                raise ApiException.of(
                    ErrorCode.CONFLICT,
                    f"{file} wurde außerhalb gelöscht. Leg die Action neu an oder lade die Seite "
                    "neu.",
                )
            if version_of(current[0]) != request.version:
                raise _changed_outside(name)
            temp = f".{file}.arr-{secrets.token_hex(6)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(temp, flags, 0o600, dir_fd=folder)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                os.fchmod(fd, current[1])
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                again = self._current(folder, name)
                if again is None or version_of(again[0]) != request.version:
                    raise _changed_outside(name)
                os.rename(temp, file, src_dir_fd=folder, dst_dir_fd=folder)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(temp, dir_fd=folder)
        except OSError as exc:
            raise _os_failed(name, exc) from None
        finally:
            os.close(folder)
        return SaveActionFileResult(
            file=ActionFile(
                name=name, content=request.content, size=len(data), version=version_of(data)
            ),
            action=self._one(name),
        )

    @staticmethod
    def _current(folder: int, name: str) -> tuple[bytes, int] | None:
        """Content and permission bits of `<name>.md`, None if there is none; a link or
        anything but a regular file is refused."""
        if entry_named(folder, name) != name + SUFFIX:
            return None  # none, or only another spelling (no case on this file system)
        try:
            info = os.stat(name + SUFFIX, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return None
        try:
            data = read_action_bytes(folder, name, listed=True)
        except ActionFileError as exc:
            raise _refused(exc) from None
        return data, stat.S_IMODE(info.st_mode)

    def _create(self, request: CreateActionRequest) -> ActionChangeResult:
        name = _checked_name(request.name.strip(" "))
        problem = check_description(request.description)
        if problem is not None:
            raise _invalid(problem, "description")
        data = new_action_text(name, request.description).encode("utf-8")
        try:
            folder = open_actions_dir(self.workfolder, create=True)
        except ActionFileError as exc:
            raise _refused(exc) from None
        assert folder is not None
        try:
            existing = entry_named(folder, name)
            created = existing is None and create_new_file(folder, name, data)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                raise _refused(ActionFileError(f"{name}{SUFFIX} ist ein Link.")) from None
            raise _os_failed(name, exc, "anlegen") from None
        finally:
            os.close(folder)
        if not created:
            there = f" als Datei {existing}" if existing and existing != name + SUFFIX else ""
            raise ApiException.of(
                ErrorCode.CONFLICT,
                f"Die Action „{name}“ gibt es schon{there}. Wähle einen anderen Namen.",
                field="name",
            )
        return ActionChangeResult(
            action=self._one(name), message=f"Action „{name}“ angelegt. Schreib jetzt den Auftrag."
        )

    def _start_actions(self) -> StartActionsResult:
        try:
            done = install_start_actions(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        return StartActionsResult(
            created=done.created, existing=done.existing, message=start_actions_message(done)
        )

    # -- ApiClient -----------------------------------------------------------------------------

    async def list_actions(self) -> list[ActionInfo]:
        return await asyncio.to_thread(self._list)

    async def get_action(self, name: str) -> ActionInfo:
        return await asyncio.to_thread(self._one, name)

    async def get_action_file(self, name: str) -> ActionFile:
        return await asyncio.to_thread(self._file, name)

    async def save_action_file(
        self, name: str, request: SaveActionFileRequest
    ) -> SaveActionFileResult:
        return await asyncio.to_thread(self._save, name, request)

    async def create_action(self, request: CreateActionRequest) -> ActionChangeResult:
        return await asyncio.to_thread(self._create, request)

    async def install_start_actions(self) -> StartActionsResult:
        return await asyncio.to_thread(self._start_actions)
