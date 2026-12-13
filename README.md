# Clatterkit for Blender

Search [Clatterkit](https://clatterkit.com) sound effects and music right inside Blender's **Video Sequencer**, listen to them, and add them to the timeline at the playhead in one click.

![Searching for "door slam" in the Clatterkit tab and adding it at the playhead in Blender 5.2](docs/demo.gif)

- Search by plain words ("heavy door slam", "whoosh for a fast transition").
- Play a preview before you use it.
- The plus button puts the sound at the playhead, on the first free channel.
- Saved projects keep their sounds in a `sounds` folder next to the `.blend` file, so the project stays portable.
- Works in Blender 3.6 and newer (as an extension in 4.2 and newer).

## Install

### Blender 4.2 and newer

1. Download `clatterkit-1.0.0.zip` from the [latest release](https://github.com/clatterkit/clatterkit-blender/releases/latest), or build it from a copy of this repository:
   `blender --command extension build --source-dir clatterkit --output-dir .`
2. In Blender: **Edit > Preferences > Get Extensions**, open the menu at the top right and choose **Install from Disk**, then pick the zip.
3. **Edit > Preferences > System > Network**: turn on **Allow Online Access**, so the add-on can reach clatterkit.com.

### Blender 3.6 to 4.1

1. Download [`clatterkit/__init__.py`](clatterkit/__init__.py) and rename it to `clatterkit.py`. (The extension zip does not work in these older versions.)
2. **Edit > Preferences > Add-ons > Install**, pick the file, and tick **Clatterkit**.

## Use

In the Video Sequencer press **N** and open the **Clatterkit** tab. Type what you need and press Enter.

- ▶ plays a preview.
- **+** downloads the sound and adds it at the playhead.
- **Free only** (on by default) shows only free CC0 sounds. Turn it off to also see paid sounds; those show a lock and a **Page** button that opens the sound on clatterkit.com.

## Sign-in and API keys

No sign-in and no API key are needed: free CC0 sounds download straight from the public [Clatterkit API](https://clatterkit.com/api/openapi.json). The add-on contains no built-in key.

Paid sounds are not downloaded inside Blender. The **Page** button opens the sound on clatterkit.com, where you sign in with your own account in your browser.

The add-on sends your search words and the label `used_for=Blender video` (so Clatterkit knows which sounds people need in Blender). It sends nothing else about you or your project. See the [privacy policy](https://clatterkit.com/privacy).

## Sounds have their own license

This repository's MIT license covers the add-on's code only, not the sounds.

- **Free sounds are CC0** (public domain): use them anywhere, no credit needed.
- **Paid sounds** follow the Clatterkit license at [clatterkit.com/license.html](https://clatterkit.com/license.html).

## Trademark

The code is MIT licensed, but the **Clatterkit name and logo are not**. If you fork this add-on, please give your fork a different name and do not use the Clatterkit logo, so people don't mistake it for the official one.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Clatterkit
