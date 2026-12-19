# Contributing

Thanks for helping. Bug reports and small, focused pull requests are welcome.

## Reporting a bug

Open an issue with your Blender version, your operating system, what you did, and what happened. Errors from **Window > Toggle System Console** (Windows) or the terminal you started Blender from help a lot. Security problems go by email instead: see [SECURITY.md](SECURITY.md).

## Working on the add-on

The add-on is one file, [`clatterkit/__init__.py`](clatterkit/__init__.py), plus [`clatterkit/blender_manifest.toml`](clatterkit/blender_manifest.toml).

1. Build a zip: `blender --command extension build --source-dir clatterkit --output-dir .`
2. In Blender: Edit > Preferences > Get Extensions, then **Install from Disk** (menu at the top right) and pick the zip. Or, while you work, link the folder: `blender --command extension install-file -r user_default -e clatterkit-1.5.1.zip`.
3. Check it still loads: `python -m py_compile clatterkit/__init__.py` and `blender --command extension validate clatterkit`.

Please keep it working in Blender 3.6 (as a legacy add-on, through `bl_info`) and in Blender 4.2 and newer (as an extension). Blender 5 renamed `sequences` to `strips`; the add-on checks for both.

## Rules

- Use only the public API documented at [clatterkit.com/api/openapi.json](https://clatterkit.com/api/openapi.json).
- Never put an API key, token or password in the code. Anything that needs an account must use the person's own sign-in.
- Respect **Allow Online Access** (`bpy.app.online_access`): no network calls when it is off.
- No extra Python packages: the add-on uses only the standard library and `bpy`.

By sending a pull request you agree that your contribution is licensed under the MIT License of this repository.
