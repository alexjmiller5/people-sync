"""Run the explicitly configured Google Contacts client."""

import json
import os
import subprocess

_SETTING = "PEOPLE_SYNC_GOOGLE_COMMAND"


class ConfigurationError(Exception):
    pass


def command() -> list[str]:
    message = f"Set {_SETTING} to the JSON argv of your dedicated Google Contacts client"
    try:
        argv = json.loads(os.environ.get(_SETTING, ""))
    except ValueError:
        raise ConfigurationError(message) from None
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(arg, str) or "\x00" in arg for arg in argv)
        or not argv[0].strip()
    ):
        raise ConfigurationError(message)
    return argv


def run(args: list[str], *, input: str | None = None) -> subprocess.CompletedProcess[str]:
    argv = command()
    env = os.environ.copy()
    env.pop("GOG_ACCESS_TOKEN", None)
    try:
        return subprocess.run([*argv, *args], input=input, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        raise ConfigurationError(f"The executable in {_SETTING} was not found") from None
