from dataclasses import dataclass
from pathlib import Path, PureWindowsPath


MAX_LOG_FILE_BYTES = 1_048_576
LOGS_DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "logs"


class LogFileError(Exception):
    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class SelectedLog:
    filename: str
    contents: str


def read_selected_log(filename: str) -> SelectedLog:
    if (
        not filename
        or filename in {".", ".."}
        or Path(filename).is_absolute()
        or PureWindowsPath(filename).drive
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
    ):
        raise LogFileError("Provide a relative filename directly under data/logs")
    if Path(filename).suffix.casefold() != ".log":
        raise LogFileError("Only .log files are supported")

    logs_directory = LOGS_DIRECTORY.resolve()
    path = logs_directory / filename
    try:
        resolved_path = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise LogFileError("The selected log file was not found", 404) from exc

    if resolved_path.parent != logs_directory:
        raise LogFileError("The selected log file must be directly under data/logs")
    if not resolved_path.is_file():
        raise LogFileError("The selected log file was not found", 404)

    with resolved_path.open("rb") as log_file:
        content = log_file.read(MAX_LOG_FILE_BYTES + 1)
    if len(content) > MAX_LOG_FILE_BYTES:
        raise LogFileError("The selected log file exceeds the 1 MB limit", 413)

    try:
        decoded_content = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LogFileError("The selected log file must contain UTF-8 text") from exc
    return SelectedLog(filename=filename, contents=decoded_content)
