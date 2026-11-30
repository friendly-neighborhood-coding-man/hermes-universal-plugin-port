"""Fixed, profile-scoped paths for UVP state."""
from pathlib import Path
import stat


PLUGIN_ID = "universal-plugin-port"


class StorageError(ValueError):
    pass


def checked_entry(path: Path, *, directory: bool) -> bool:
    """Return False for an absent entry and reject links and unexpected types."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink != 1)):
        raise StorageError("Unsafe UVP storage entry")
    return True


def profile_directory(home: Path, *parts: str) -> Path:
    if not home.is_absolute() or ".." in home.parts or not checked_entry(home, directory=True):
        raise StorageError("Hermes home must be an existing real directory")
    path = home.resolve(strict=True)
    for part in parts:
        if not part or part in {".", ".."} or any(c in part for c in "/\\:"):
            raise StorageError("Invalid UVP storage directory")
        path = path / part
        checked_entry(path, directory=True)
    return path


def plugin_subdir(name: str, *, standalone_home: Path | None = None) -> Path:
    if standalone_home is not None:
        # The standalone CLI has no Hermes dependency, but uses the same layout.
        return profile_directory(standalone_home, "plugin-data", PLUGIN_ID, name)

    from hermes_constants import get_hermes_home
    from plugins.plugin_storage import plugin_data_dir

    home = get_hermes_home()
    # Hermes creates the plugin root on access. Check the entire path first.
    before = profile_directory(home, "plugin-data", PLUGIN_ID, name)
    root = Path(plugin_data_dir(PLUGIN_ID))
    after = profile_directory(home, "plugin-data", PLUGIN_ID, name)
    if root.resolve() != after.parent or before != after:
        raise StorageError("Hermes plugin storage is outside the active profile")
    return after
