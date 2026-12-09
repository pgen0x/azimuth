"""Give every redis-cli subprocess the profile's Redis password.

The scripts talk to Redis through `redis-cli`, which authenticates from the
REDISCLI_AUTH environment variable. The 20s monitor loop sources the profile
.env every tick, so its children have it. Anything started another way (the
scoreboard run by hand, a Hermes cron or agent turn, a backfill) inherits no
password, and Redis answers "NOAUTH Authentication required." to every call:
reads come back as garbage that callers treat as empty, writes are dropped.

ensure_redis_auth() fills REDISCLI_AUTH into os.environ from the profile .env
when the caller's environment lacks it. Child processes inherit it, so every
existing redis-cli call works unchanged. An env value already set always wins.
The password is never printed or logged.
"""
import os

KEY = "REDISCLI_AUTH"


def read_env_value(path, key=KEY):
    """The last `key=` assignment in a dotenv file, or None. Accepts `export `,
    single or double quotes, and an unquoted value's trailing ` # comment`."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    found = None
    for line in lines:
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, sep, value = line.partition("=")
        if not sep or name.strip() != key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].strip()
        found = value
    return found


def ensure_redis_auth(*profile_dirs):
    """Set REDISCLI_AUTH from the first `<dir>/.env` that defines it, unless the
    environment already has a non-empty value. Returns True when a password is in
    the environment afterwards (never the password itself)."""
    if os.environ.get(KEY):
        return True
    for profile in profile_dirs:
        if not profile:
            continue
        value = read_env_value(os.path.join(str(profile), ".env"))
        if value:
            os.environ[KEY] = value
            return True
    return False
