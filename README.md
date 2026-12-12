# rk-blender
 Blender addon for importing .rk files

# Installation
Before installing, you have to build the extension.

## Setup

Before running any command, you need to have a both Blender and Python installed.

**Requirements**
- The latest version of [Blender](https://blender.org/download/). Make sure the Blender executable is on the PATH (so you can type `blender` into the command line to start it). This will not support anything below 5.1.
- [UV](https://docs.astral.sh/uv/) or [Python](https://python.org/download/) 3.13 (uv is easier).


You then need to install the extension builder program with


```shell
uv tool install blender-extension-builder --python 3.13
```

or if you're not using uv

```shell
pip install blender-extension-builder
```

If you get an error about `pip` not being a command, add `py -m` or `python -m` before the command.

Keep in mind the python version has to be 3.13, otherwise it won't work. This is why uv is easier.

## Building
First you need to download the repo. Either download the source code as zip and extract it, or run the following (git has to be installed)

```shell
git clone https://github.com/ego-lay-atman-bay/rk-blender/
cd rk-blender
```

Go into the project folder and enter the terminal (if you ran the above commands, you're already in it)

```shell
bbext -I -e
```

Sometimes you may need to uninstall before installing, or ignore the cache, and those can be enabled with `-u/--uninstall` and `--no-cache` respectively.

If you get a warning saying that blender is using a different python version, then uninstall blender-extension-builder (`uv tool uninstall blender-extension-builder`) and reinstall it changing the `--python` version to whatever the message says.

This is just my custom made extension builder that handles gathering the wheels for me (especially since the dependencies can update, and I don't want to manually gather those).

This should build and install the extension. If you don't want to install with the same command, you can either run this command, or install the resulting zip file (in the new `dist` folder) through the gui (by dragging and dropping the zip file into blender).

```shell
blender --command extension install-file dist/rk_format-1.0.0.zip --repo user_default
```

Open Blender, and go into preferences, add-ons, then enable "RK Format" (it may already be installed).


If you want to build the extension for all platforms (such as distributing or something), then just run this command.

```shell
bbext -a --split-platforms
```

## Using

To load a `.rk` file, just drag and drop it into blender. You can also load a `.rk` file by going to **file > Import > Import RK file**.

### Hair animation

Hair meshes using the `rkponyhair0` shader get an **RK Mane Wave** Geometry Nodes modifier that reproduces the game's mane deformation. It is placed before the Armature modifier, matching the game shader (which deforms the rest pose before skinning).

The animation is controlled by two custom properties on the hair material:

- `uv_scroll_speed`: how fast the game's user vector advances (defaults to `0.15`, the value used by Celestia, Luna and Future Twilight).
- `uv_scroll_offset`: the phase offset from the material's `UserVector0_0` value.

Both the mane geometry and the UV scroll are driven from the same time value. Use **RK Tools > Fit scrolling textures** to set the scene's end frame to a seamless loop.

### Animation events and blinking

You can load a `.anim` file onto a loaded model either by dragging and dropping it, or by going to **File > Import > Import RK .anim File**. Note, the armature has to be selected for it to import. You can find the `.anim` and `.xml` files used for a pony in `gameobjectdata.xml`, the same place you find the model name.

The `.anim` importer automatically loads the `.xml` file with the same name (for example `pony_type01.anim` uses `pony_type01.xml`). Use the **Events XML** field in the import popup to choose a different file. You can either enter the name of a file in the same folder as the `.anim` file, such as `pony_type09.xml`, or an absolute path to a file, such as `/home/USERNAME/pony_type06.xml`. While there is a button to open a file selector, it only works in the popup when you drag and drop a `.anim` file into blender, it doesn't work when you select a file through the file menu.

Animations are loaded as blender actions, which can be switched between in the object Animation section, or the Action Editor.

XML `SubObject` events animate prop/sub-object visibility, and `EyeSet` events animate the armature's single **Eye State** property. The open, shut, happy and frown eye meshes are driven from the computed current state.

The armature's **RK Eyes** panel (in Object Properties, and in the RK Tools sidebar) has these controls:

- **Eye State**: `None`, `Open`, `Closed`, `Happy` or `Frown`. Imported actions key this property, and you can set or keyframe it yourself (use Constant interpolation for discrete changes).
- **Enable Blink**: This tells the driver whether the pony can blink. This can also be set by keyframes, and is used by imported animations.
- **Blink Seed**: changes the deterministic blink schedule.

The driver writes the resolved value to the armature's data `current_eye_state` custom property, and the eye meshes read it.

Blinking is procedural rather than a named clip. A driver picks 2–5 second open intervals and 0.1 second closed intervals from a seeded pseudo-random schedule based on scene time, so scrubbing is deterministic and clips do not need baked blink keys. This also works without an event XML; the eyes then default to Auto and blink normally.

Disable **Animate blinking** during import to disable the blink timer. Note, this can't easily be changed after import. Visibility and eye state are applied to the mesh objects with drivers on `hide_viewport` and `hide_render`, so they follow the same scene time as the skeleton.

## Updating
When you want to update the extension, just build it and install it again. However the dependencies won't be updated automatically. In order to update the dependencies, just disable the add-on, close Blender, open Blender, then enable the add-on. bbext does all this automatically, though sometimes you have to add `-u` to make sure the dependencies get updated.
