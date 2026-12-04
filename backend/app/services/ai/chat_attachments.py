"""Stage original chat uploads for one Harness run."""

import re
import shutil
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

from starlette.datastructures import UploadFile


@dataclass(frozen=True, slots=True)
class ChatAttachment:
    name: str
    path: Path
    content_type: str


def stage_chat_attachments(uploads: list[UploadFile], cleanup: ExitStack) -> tuple[ChatAttachment, ...]:
    attachments = []
    for index, upload in enumerate(uploads, start=1):
        basename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(character for character in basename if character.isprintable()) or f"attachment-{index}"
        suffix = PurePosixPath(name).suffix
        extension = suffix.lower() if re.fullmatch(r"\.[a-zA-Z0-9]{1,20}", suffix) else ""
        with NamedTemporaryFile(prefix="manufoundry-chat-", suffix=extension, delete=False) as target:
            path = Path(target.name)
            cleanup.callback(path.unlink, missing_ok=True)
            shutil.copyfileobj(upload.file, target)
        attachments.append(ChatAttachment(name, path, upload.content_type or "application/octet-stream"))
    return tuple(attachments)
