# Clatterkit for Blender

Search [Clatterkit](https://clatterkit.com) sound effects and music inside Blender, in the **3D view** and the **Video Sequencer**. Listen, then put the sound on the right frame or on an object.

![The Clatterkit panel beside a timeline in Blender 5.2, with a whoosh lined up to the playhead](docs/editor.png)

- **Search** by plain words ("heavy door slam", "whoosh for a fast transition"). Click the waveform to listen from any point, and drag its handles to trim.
- **Add** puts the sound at the playhead. Or drag it onto any channel.
- **Add on hit** puts the loudest moment, like the slam, right on the playhead.
- **Try another** swaps the sound of a strip for a similar one. Its place, volume and fades stay.
- **Attach** makes the sound come from the selected object or bone. It moves with it and gets quieter far from the camera.
- **Saved** and **Recent** keep the sounds you star and the last ones you used.
- Saved projects keep their sounds in a `sounds` folder next to the `.blend` file, so the project stays portable.

![The Clatterkit panel in the 3D view, with a door sound attached to a cube](docs/3d-view.png)

## Install

### Blender 4.2 and newer

The easiest way: open [clatterkit.com/blender](https://clatterkit.com/blender/) and drag the button into Blender. When a new version is out, the panel shows an **Update** button.

Or install the file:

1. Download `clatterkit-1.5.1.zip` from the [latest release](https://github.com/clatterkit/clatterkit-blender/releases/latest), or build it from a copy of this repository:
   `blender --command extension build --source-dir clatterkit --output-dir .`
2. In Blender: **Edit > Preferences > Get Extensions**, open the menu at the top right and choose **Install from Disk**, then pick the zip.
3. **Edit > Preferences > System > Network**: turn on **Allow Online Access**, so the add-on can reach clatterkit.com.

### Blender 3.6 to 4.1

1. Download [`clatterkit/__init__.py`](clatterkit/__init__.py) and rename it to `clatterkit.py`. (The extension zip does not work in these older versions.)
2. **Edit > Preferences > Add-ons > Install**, pick the file, and tick **Clatterkit**.

These versions show the same tools with Blender's standard buttons.

## Use

In the 3D view or the Video Sequencer press **N** and open the **Clatterkit** tab. Type what you need and press Enter.

- **Up** and **Down** move through the list while the mouse is over the panel, and **Space** plays or stops.
- In the 3D view, select an object to **Attach** sounds to it, or switch to **Timeline** to add them there.
- The **three dots** hold sign-in, **Free only** and the other settings.

## Sign-in and privacy

You don't need an account to search, listen and add a few sounds a day. With a free account you can add free sounds as often as you need, within fair use, and your favorites follow you. **Sign in** opens clatterkit.com in your browser; the add-on never sees your password. The sign-in is stored on your computer, not in the `.blend` file. The add-on contains no built-in key.

The add-on sends clatterkit.com your search words, the sounds you play or add, its version, and the label `used_for=Blender video` (so Clatterkit knows which sounds people need in Blender). It does not send your project. See the [privacy policy](https://clatterkit.com/privacy).

## Sounds have their own license

This repository's MIT license covers the add-on's code only, not the sounds.

- Every sound is free during the beta.
- **Most are CC0** (public domain): use them anywhere, no credit needed.
- **The rest** follow the Clatterkit license at [clatterkit.com/license.html](https://clatterkit.com/license.html).

## Trademark

The code is MIT licensed, but the **Clatterkit name and logo are not**. If you fork this add-on, please give your fork a different name and do not use the Clatterkit logo, so people don't mistake it for the official one.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Clatterkit
