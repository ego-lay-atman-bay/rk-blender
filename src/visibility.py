"""Import XML visibility events and drive procedural eye blinking.

The game drives SubObject visibility and eye expressions from event XML.  It
also blinks procedurally instead of storing blink as a named clip.  Blender
cannot animate object visibility from a pose action directly, so each controlled
mesh is hidden through a driver reading a custom property on the armature.  The
imported action animates those custom properties, which keeps visibility in sync
with the skeletal action and lets every clip carry its own defaults.

Eye blinking is not baked into actions.  The ``rk_eye.state`` enum is
the expression control and the user override. When ``rk_eyes.blink_enabled`` is set,
it alternates between open and closed eyes using a deterministic seeded blink
schedule. When it is set to False, ``rk_eye.state`` is the set state without blinks.
The driver writes the computed integer to the ``current_eye_state`` custom property
the eye meshes read, so scrubbing is stable and each clip does not need its
own blink keys.
"""
from __future__ import annotations

import bisect
import math
import threading
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

import bpy

if TYPE_CHECKING:
    from luna_kit.model.anim import Animation
    from luna_kit.model.anim_xml import AnimXml

EYE_MODES = ('None', 'Open', 'Closed', 'Happy', 'Frown')
EYE_MODE_INDEX = {mode: index for index, mode in enumerate(EYE_MODES)}
EYE_SUFFIXES = {
    'Open': 'eyes_open',
    'Closed': 'eyes_shut',
    'Happy': 'eyes_happy',
    'Frown': 'eyes_frown',
}
EYE_STATE_ITEMS = (
    ('NONE', "None", "Hide all eye meshes", EYE_MODE_INDEX['None']),
    ('OPEN', "Open", "Show the open eyes", EYE_MODE_INDEX['Open']),
    ('CLOSED', "Closed", "Show the closed eyes", EYE_MODE_INDEX['Closed']),
    ('HAPPY', "Happy", "Show the happy eyes", EYE_MODE_INDEX['Happy']),
    ('FROWN', "Frown", "Show the frown eyes", EYE_MODE_INDEX['Frown']),
)

BLINK_OPEN_MIN = 2
BLINK_OPEN_CHOICES = 4  # 2, 3, 4 or 5 seconds, matching the native cycle.
BLINK_CLOSED_SECONDS = 0.1
_EPSILON = 1e-9
_MASK64 = (1 << 64) - 1
_blink_cache: dict[int, list[float]] = {}
_blink_lock = threading.Lock()
_eye_properties_registered = False


class RKEyeSettings(bpy.types.PropertyGroup):
    """Eye controls shared by imported actions and the user."""

    state: bpy.props.EnumProperty(
        name="Eye State",
        description="Eye expression",
        items=EYE_STATE_ITEMS,
        default='OPEN',
    )
    blink_enabled: bpy.props.BoolProperty(
        name="Enable Blink",
        description="Allow blinking using blink schedule",
        default=True,
    )
    blink_seed: bpy.props.IntProperty(
        name="Blink Seed",
        description="Seed for the deterministic procedural blink schedule",
        default=0,
        min=0,
    )
    enabled: bpy.props.BoolProperty(
        name="Eye Controls",
        description="Set when this armature has eye meshes",
        default=False,
        options={'HIDDEN'},
    )


def register_eye_properties() -> None:
    """Register the enum-backed eye controls and attach them to objects."""
    global _eye_properties_registered
    if _eye_properties_registered:
        return
    try:
        bpy.utils.register_class(RKEyeSettings)
    except ValueError:
        # The class is already registered (for example after a script reload).
        pass
    if 'rk_eye' not in bpy.types.Object.bl_rna.properties:
        bpy.types.Object.rk_eye = bpy.props.PointerProperty(
            type=RKEyeSettings,
            name="RK Eyes",
        )
    _eye_properties_registered = True


def unregister_eye_properties() -> None:
    global _eye_properties_registered
    if not _eye_properties_registered:
        return
    if 'rk_eye' in bpy.types.Object.bl_rna.properties:
        del bpy.types.Object.rk_eye
    try:
        bpy.utils.unregister_class(RKEyeSettings)
    except (ValueError, RuntimeError):
        pass
    _eye_properties_registered = False


@dataclass
class VisibilityTrack:
    """One property's keys, in action-local frames."""
    prop_name: str
    frames: list[float]
    values: list[float]
    integer: bool = False
    data_path: str | None = None


def mesh_name(obj: bpy.types.Object) -> str:
    """Use the source RK mesh name when the importer recorded it."""
    value = obj.get('rk_mesh_name')
    return str(value) if value else obj.name


def resolve_eye_meshes(
    mesh_objects: list[bpy.types.Object],
) -> dict[str, list[bpy.types.Object]]:
    result: dict[str, list[bpy.types.Object]] = {state: [] for state in EYE_SUFFIXES}
    for obj in mesh_objects:
        name = mesh_name(obj)
        for state, suffix in EYE_SUFFIXES.items():
            if name.endswith(suffix):
                result[state].append(obj)
                break
    return result


def resolve_subobjects(
    anim_xml: 'AnimXml',
    model_stems: list[str],
    mesh_objects: list[bpy.types.Object],
) -> dict[str, tuple[bpy.types.Object, bool]]:
    """Bind XML SubObject IDs to already imported meshes.

    The model filename usually names the MeshList entry, but rigs and LODs can
    differ (a model may use a rig whose entry contains several character
    variants).  If no stem matches, choose the entry with the most mesh-name
    matches instead of silently applying another entry's IDs.
    """
    by_name: dict[str, bpy.types.Object] = {}
    for obj in mesh_objects:
        by_name.setdefault(mesh_name(obj), obj)

    entries = None
    for stem in model_stems:
        if not stem:
            continue
        entries = anim_xml.find_subobjects(stem)
        if entries is not None:
            break

    if entries is None:
        best_count = 0
        for candidate in anim_xml.subobjects.values():
            matches = sum(1 for item in candidate if item.name in by_name)
            if matches > best_count:
                best_count = matches
                entries = candidate
        if best_count == 0:
            entries = None

    if not entries:
        return {}

    result: dict[str, tuple[bpy.types.Object, bool]] = {}
    for item in entries:
        obj = by_name.get(item.name)
        if obj is not None:
            result[item.id] = (obj, item.default_visible)
    return result


def _mix64(value: int) -> int:
    """SplitMix64 finalizer, used as a stable stateless hash."""
    value = (value + 0x9E3779B97F4A7C15) & _MASK64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK64
    return value ^ (value >> 31)


def _open_seconds(seed: int, index: int) -> int:
    slot = ((seed & _MASK64) ^ (index * 0x9E3779B97F4A7C15)) & _MASK64
    return BLINK_OPEN_MIN + _mix64(slot) % BLINK_OPEN_CHOICES


def blink_is_closed(seconds: float, seed: int) -> bool:
    """Return whether the seeded blink schedule is in a closed interval."""
    if not math.isfinite(seconds) or seconds < 0.0:
        return False

    with _blink_lock:
        starts = _blink_cache.setdefault(seed, [])
        while not starts or starts[-1] <= seconds:
            previous_end = (starts[-1] + BLINK_CLOSED_SECONDS
                            if starts else 0.0)
            starts.append(previous_end + _open_seconds(seed, len(starts)))

        index = bisect.bisect_right(starts, seconds) - 1
        return index >= 0 and seconds < starts[index] + BLINK_CLOSED_SECONDS


def current_eye_state(
    frame: int,
    fps: int,
    fps_base: float,
    seed: float,
    state: int,
    blink_possible: bool,
    enable_blink: bool,
) -> int:
    """Driver entry point: resolve a numeric eye state for this frame.

    ``state`` is the enum's integer value.  every value is a concrete ``EYE_MODES`` index.
    """
    state = int(round(float(state)))
    if not blink_possible or not enable_blink:
        return min(state, len(EYE_MODES) - 1)
    
    if state == EYE_MODE_INDEX['None']:
        return state

    fps = float(fps)
    fps_base = float(fps_base) or 1.0
    if not math.isfinite(fps) or fps <= 0.0:
        return min(state, len(EYE_MODES) - 1)

    seconds = (float(frame) - 1.0) * fps_base / fps
    if blink_is_closed(seconds, int(seed)):
        return EYE_MODE_INDEX['Closed']
    return min(state, len(EYE_MODES) - 1)


DRIVER_FUNCTIONS = {'rk_current_eye_state': current_eye_state}


def register_driver_functions() -> None:
    bpy.app.driver_namespace.update(DRIVER_FUNCTIONS)


def unregister_driver_functions() -> None:
    for name in DRIVER_FUNCTIONS:
        bpy.app.driver_namespace.pop(name, None)


register_driver_functions()


class VisibilityImport:
    """Per-import state for SubObject/EyeSet/blink controls."""

    def __init__(
        self,
        armature: bpy.types.Object,
        mesh_objects: list[bpy.types.Object],
        anim_xml: 'AnimXml | None',
        model_stems: list[str],
        *,
        animate_blink: bool = True,
    ):
        register_driver_functions()
        register_eye_properties()
        self.armature = armature
        self.mesh_objects = list(mesh_objects)
        self.anim_xml = anim_xml
        self.animate_blink = animate_blink

        self.eyes = resolve_eye_meshes(self.mesh_objects)
        self.eye_objects = [obj for values in self.eyes.values() for obj in values]
        self.blink_possible = bool(self.eyes['Open'] and self.eyes['Closed'])
        self.subobjects = (
            resolve_subobjects(anim_xml, model_stems, self.mesh_objects)
            if anim_xml is not None else {}
        )
        if self.eye_objects:
            eye_set = set(self.eye_objects)
            self.subobjects = {
                event_id: target
                for event_id, target in self.subobjects.items()
                if target[0] not in eye_set
            }

        self.prop_names: dict[bpy.types.Object, str] = {}
        self.defaults: dict[bpy.types.Object, bool] = {
            obj: visible for obj, visible in self.subobjects.values()
        }
        for obj in self.defaults:
            self._register_subobject_control(obj)

        if self.eye_objects:
            self._setup_eyes(model_stems)

    def _register_subobject_control(self, obj: bpy.types.Object) -> None:
        prop_name = obj.get('rk_vis_prop')
        if not prop_name:
            base = ''.join(char if char.isalnum() or char == '_' else '_'
                           for char in obj.name)
            prop_name = f'rk_vis_{base}'
            used = {str(other.get('rk_vis_prop')) for other in self.mesh_objects
                    if other.get('rk_vis_prop')}
            candidate = prop_name
            index = 2
            while candidate in used:
                candidate = f'{prop_name}_{index}'
                index += 1
            prop_name = candidate
            obj['rk_vis_prop'] = prop_name

        prop_name = str(prop_name)
        self.prop_names[obj] = prop_name
        self.armature[prop_name] = 1.0 if self.defaults[obj] else 0.0
        _ensure_driver(
            obj,
            'hide_viewport',
            '1 - visible',
            [('visible', 'OBJECT', self.armature, f'["{prop_name}"]')],
        )
        _ensure_driver(
            obj,
            'hide_render',
            '1 - visible',
            [('visible', 'OBJECT', self.armature, f'["{prop_name}"]')],
        )
        obj.hide_set(False)

    def _setup_eyes(self, model_stems: list[str]) -> None:
        armature = self.armature

        settings = armature.rk_eye
        if not settings.enabled:
            settings.enabled = True
            stem = next((value for value in model_stems if value), armature.name)
            settings.blink_seed = zlib.crc32(stem.encode('utf-8')) & 0x7fffffff
            settings.state = 'OPEN'
            settings.blink_enabled = True
        if armature.animation_data is not None:
            for existing in list(armature.animation_data.drivers):
                if existing.data_path == '["current_eye_state"]':
                    armature.animation_data.drivers.remove(existing)
        armature.pop('current_eye_state', None)
        armature.data['current_eye_state'] = EYE_MODE_INDEX['Open']

        self._ensure_current_state_driver()

        for state, objects in self.eyes.items():
            state_index = EYE_MODE_INDEX[state]
            for obj in objects:
                expression = f'state != {state_index}'
                variables = [
                    ('state', 'ARMATURE', armature.data, '["current_eye_state"]'),
                ]
                _ensure_driver(obj, 'hide_viewport', expression, variables)
                _ensure_driver(obj, 'hide_render', expression, variables)
                # Static eye selection uses the per-view-layer hide flag, which
                # a visibility driver cannot override.
                obj.hide_set(False)

    def _ensure_current_state_driver(self) -> None:
        armature = self.armature
        scene: bpy.types.Scene = bpy.context.scene
        variables = [
            ('fps', 'SCENE', scene, 'render.fps'),
            ('fps_base', 'SCENE', scene, 'render.fps_base'),
            ('seed', 'OBJECT', armature, 'rk_eye.blink_seed'),
            ('state', 'OBJECT', armature, 'rk_eye.state'),
            ('blink_enabled', 'OBJECT', armature, 'rk_eye.blink_enabled'),
        ]
        blink_possible = self.animate_blink and bool(self.blink_possible)

        _ensure_driver(
            armature.data,
            '["current_eye_state"]',
            'rk_current_eye_state(frame, fps, fps_base, seed, state, '
            f'{blink_possible}, blink_enabled)',
            variables,
        )

    def tracks_for_clip(
        self,
        clip: 'Animation',
        first_index: int,
        last_index: int,
        scene_fps: float,
    ) -> list[VisibilityTrack]:
        """Build every controlled property's keys for one clip.

        ``first_index``/``last_index`` are the clamped source frame bounds used
        by the skeletal importer; XML frame indices are relative to the clip
        start.  Blink itself is not keyed; only eye-expression changes are.
        """
        if not self.defaults and not self.eye_objects:
            return []

        fps = float(clip.fps) if clip.fps else 30.0
        if not math.isfinite(fps) or fps <= 0:
            fps = 30.0
        relative_last = max(0, last_index - first_index)
        frames = sorted(
            (frame for frame in (self.anim_xml.frames_for(clip.name)
                                if self.anim_xml is not None else ())
            if frame.index <= relative_last),
            key=lambda f: f.index,
        )

        tracks: list[VisibilityTrack] = []
        if self.defaults:
            values: dict[bpy.types.Object, tuple[list[float], list[float]]] = {
                obj: ([0.0], [1.0 if visible else 0.0])
                for obj, visible in self.defaults.items()
            }
            for frame in frames:
                time = frame.index / fps
                for event in frame.subobjects:
                    target = self.subobjects.get(event.id)
                    if target is None:
                        continue
                    obj, _default = target
                    _append_key(*values[obj], time, 1.0 if event.visible else 0.0)

            for obj, (times, key_values) in values.items():
                tracks.append(VisibilityTrack(
                    prop_name=self.prop_names[obj],
                    frames=_to_action_frames(times, scene_fps),
                    values=key_values,
                ))

        if self.eye_objects:
            initial_state = EYE_MODE_INDEX['Open']
            state_times = [0.0]
            state_values = [initial_state]

            blink_enabled_times = [0.0]
            blink_enabled_values = [True]

            for frame in frames:
                if frame.eye_set is None:
                    continue
                time = frame.index / fps
                _append_key(state_times, state_values, time,
                    _eye_state_value(frame.eye_set)
                )
                _append_key(
                    blink_enabled_times,
                    blink_enabled_values,
                    time,
                    frame.eye_set.enable_blink,
                )

            tracks.append(VisibilityTrack(
                prop_name='state',
                frames=_to_action_frames(state_times, scene_fps),
                values=state_values,
                integer=True,
                data_path='rk_eye.state',
            ))
            tracks.append(VisibilityTrack(
                prop_name='state',
                frames=_to_action_frames(blink_enabled_times, scene_fps),
                values=blink_enabled_values,
                integer=True,
                data_path='rk_eye.blink_enabled',
            ))

        return tracks

    def apply(
        self,
        tracks: list[VisibilityTrack],
        fcurves,
        write_fcurve: Callable[..., None],
    ) -> None:
        for track in tracks:
            data_path = track.data_path or f'["{track.prop_name}"]'
            if track.values and track.data_path is None:
                value = track.values[0]
                if track.integer:
                    value = int(round(value))
                self.armature[track.prop_name] = value
            write_fcurve(
                fcurves,
                track.frames,
                track.values,
                data_path,
                0,
                interpolation='CONSTANT',
            )


def _ensure_driver(
    target: bpy.types.ID,
    data_path: str,
    expression: str,
    variables: list[tuple[str, str, bpy.types.ID, str]],
) -> bpy.types.FCurve:
    animation_data = target.animation_data
    if animation_data is None:
        animation_data = target.animation_data_create()

    fcurve = next(
        (item for item in animation_data.drivers
         if item.data_path == data_path and item.array_index == 0),
        None,
    )
    if fcurve is None:
        fcurve = target.driver_add(data_path)

    driver = fcurve.driver
    driver.type = 'SCRIPTED'
    while driver.variables:
        driver.variables.remove(driver.variables[0])

    for name, id_type, id_block, path in variables:
        variable = driver.variables.new()
        variable.name = name
        variable.type = 'SINGLE_PROP'
        driver_variable = variable.targets[0]
        driver_variable.id_type = id_type
        driver_variable.id = id_block
        driver_variable.data_path = path

    driver.expression = expression
    fcurve.mute = False
    return fcurve


def _eye_state_value(eye_set) -> int:
    return EYE_MODE_INDEX.get(eye_set.mode, EYE_MODE_INDEX['Open'])


def _append_key(
    times: list[float],
    values: list[float],
    time: float,
    value: float,
) -> None:
    if times and abs(time - times[-1]) <= _EPSILON:
        values[-1] = value
        return
    if values and values[-1] == value:
        return
    times.append(time)
    values.append(value)


def _to_action_frames(times: list[float], scene_fps: float) -> list[float]:
    if not times:
        return []
    frames = [1.0 + time * scene_fps for time in times]
    for index in range(1, len(frames)):
        if frames[index] <= frames[index - 1]:
            frames[index] = frames[index - 1] + _EPSILON
    return frames
