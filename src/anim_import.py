import math
import os
from pathlib import Path

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix, Quaternion, Vector

from luna_kit.model.anim import Anim, Animation

from .visibility import VisibilityImport

# Game -> Blender coordinate remap (matches mesh vertex swizzle: -z, -x, -y).
GAME_TO_BLENDER = Matrix((
    (0.0, 0.0, -1.0, 0.0),
    (-1.0, 0.0, 0.0, 0.0),
    (0.0, -1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))
GAME_TO_BLENDER_INV = GAME_TO_BLENDER.inverted()


class ImportRKAnimData(Operator, ImportHelper):
    """Import RK animation files"""
    bl_idname = "import_scene.rk_anim_data"
    bl_label = "Import RK Anim Format"
    filename_ext = ".anim"

    filepath: StringProperty(subtype="FILE_PATH", options={'SKIP_SAVE'}) # type: ignore
    directory: StringProperty(subtype='DIR_PATH', options={'SKIP_SAVE', 'HIDDEN'}) # type: ignore
    files: bpy.props.CollectionProperty(
        type = bpy.types.OperatorFileListElement,
        options={'SKIP_SAVE', 'HIDDEN'},
    ) # type: ignore

    filter_glob: StringProperty(
        default="*.anim",
        options={'HIDDEN'},
        maxlen=255,
    )  # type: ignore

    animation_filter: StringProperty(
        name="Animation filter",
        description="Only import clips whose name contains this text (leave empty to import all)",
        default="",
    )  # type: ignore

    xml_file: StringProperty(
        name="Events XML",
        description="Optional XML with SubObject/EyeSet events (defaults to the .xml beside the .anim). Can be a name of a file in the same directory, or an absolute path to a file somewhere else.",
        subtype="FILE_PATH",
        default="",
    )  # type: ignore

    animate_blink: BoolProperty(
        name="Animate blinking",
        description="Convert Open eye events with blinking enabled to Auto instead of a static Open",
        default=True,
    )  # type: ignore

    def invoke(self, context, event):
        return self.invoke_popup(context)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'animation_filter')
        layout.prop(self, 'xml_file')
        layout.prop(self, 'animate_blink')

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj is None or obj.type != 'ARMATURE':
            cls.poll_message_set("Armature must be selected")
            return False
        
        return True

    def execute(self, context: bpy.types.Context):
        self.report({'INFO'}, f"Importing {self.filepath}")
        obj = context.object
        if obj is None or obj.type != 'ARMATURE':
            self.report({'ERROR'}, 'Select an armature object to apply the animation to')
            return {'CANCELLED'}
        
        files = [self.filepath]
        
        if not self.directory:
            if not self.filepath:
                return {'CANCELLED'}
        else:
            if self.files:
                files = [os.path.join(self.directory, file.name) for file in self.files]
        
        for file in files:
            self.import_anim_file(file, context, obj)
        
        return {'FINISHED'}

    def import_anim_file(self, filename: str, context: bpy.types.Context, obj: bpy.types.Object):
        anim_path = Path(filename)
        csv_path = anim_path.with_suffix('.csv')
        rk_anim = Anim(filename, csv_file=str(csv_path) if csv_path.is_file() else None)
        anim_xml, xml_path = self._load_anim_xml(anim_path)

        pose_bones_by_index: dict[int, bpy.types.PoseBone] = {}
        for pb in obj.pose.bones:
            idx = pb.bone.get('rk_index')
            if idx is not None:
                pose_bones_by_index[int(idx)] = pb
        if not pose_bones_by_index:
            for i, pb in enumerate(obj.pose.bones):
                pose_bones_by_index[i] = pb

        for pb in obj.pose.bones:
            pb.rotation_mode = 'QUATERNION'

        animations = list(rk_anim.animations.values())
        if self.animation_filter:
            filt = self.animation_filter.lower()
            animations = [a for a in animations if filt in a.name.lower()]
        if not animations:
            animations = [Animation(
                name=rk_anim.name or 'anim',
                start=0,
                end=max(0, int(rk_anim.header.frame_count) - 1),
                fps=30.0,
            )]

        visibility = None
        mesh_objects = self._mesh_objects(obj, context)
        if mesh_objects:
            model_stem = str(obj.get('rk_model_stem') or '')
            data_name = obj.data.name if obj.data is not None else ''
            stems = list(dict.fromkeys(
                stem for stem in (model_stem, anim_path.stem, obj.name, data_name)
                if stem
            ))
            visibility = VisibilityImport(
                obj,
                mesh_objects,
                anim_xml,
                stems,
                animate_blink=self.animate_blink,
            )
            if anim_xml is not None and xml_path is not None:
                self.report({'INFO'}, f'Visibility events: {xml_path.name}')

        imported = 0
        for clip in animations:
            if self._import_clip(context, obj, rk_anim, clip, pose_bones_by_index,
                                 visibility):
                imported += 1

        self.report({'INFO'}, f'Imported {imported} animation(s)')

    def _load_anim_xml(self, anim_path: Path):
        candidates = []
        if self.xml_file:
            xml_file: str = self.xml_file
            if not xml_file.endswith('.xml'):
                xml_file += '.xml'
            
            candidates.append(anim_path.parent/Path(xml_file))
            candidates.append(Path(bpy.path.abspath(self.xml_file)))
        candidates.append(anim_path.with_suffix('.xml'))

        print(f'xml candidates: {candidates}')

        seen = set()
        for candidate in candidates:
            candidate = candidate.expanduser()
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            if not candidate.is_file():
                continue
            try:
                from luna_kit.model.anim_xml import read_anim_xml
                return read_anim_xml(candidate), candidate
            except Exception as error:
                self.report(
                    {'WARNING'},
                    f'Could not read animation events {candidate.name}: {error}',
                )
                return None, None

        if self.xml_file:
            self.report({'WARNING'}, f'Animation events XML not found: {self.xml_file}')
        return None, None

    def _mesh_objects(self, armature: bpy.types.Object,
                      context: bpy.types.Context) -> list[bpy.types.Object]:
        result: list[bpy.types.Object] = []
        seen: set[str] = set()

        for child in armature.children_recursive:
            if child.type == 'MESH' and child.name not in seen:
                seen.add(child.name)
                result.append(child)

        # Also accept meshes that are only bound with an armature modifier.
        for scene_obj in context.scene.objects:
            if scene_obj.type != 'MESH' or scene_obj.name in seen:
                continue
            if any(modifier.type == 'ARMATURE' and modifier.object == armature
                   for modifier in scene_obj.modifiers):
                seen.add(scene_obj.name)
                result.append(scene_obj)

        return result

    def _import_clip(self, context, obj, rk_anim, clip, pose_bones_by_index,
                     visibility: VisibilityImport | None = None):
        frame_count = int(rk_anim.header.frame_count)
        bone_count = int(rk_anim.header.bone_count)
        start = max(0, int(clip.start))
        end = min(int(clip.end), frame_count - 1)
        if end < start:
            return False

        fps = float(clip.fps) if clip.fps else 30.0
        scene_fps = context.scene.render.fps / context.scene.render.fps_base
        frame_step = scene_fps / fps if fps else 1.0

        action = bpy.data.actions.new(name=clip.name)
        action.use_fake_user = True
        if obj.animation_data is None:
            obj.animation_data_create()
        obj.animation_data.action = action

        slot = None
        # Blender 4.4+/5.x slotted actions
        if hasattr(action, "slots"):
            slot = action.slots.new(id_type='OBJECT', name=obj.name)
            if hasattr(obj.animation_data, "action_slot"):
                obj.animation_data.action_slot = slot

        raw = rk_anim.raw_frames
        ordered_pose_bones = sorted(
            pose_bones_by_index.items(),
            key=lambda item: self._bone_depth(item[1]),
        )

        # Precompute per-frame pose values (frame-then-bone order so parent
        # matrices are current) and store per-bone for bulk fcurve writes.
        frame_numbers = []
        bone_samples: dict[int, dict[str, list[float]]] = {}
        rest_local: dict[int, Matrix] = {}
        rest_local_inv: dict[int, Matrix] = {}
        parent_by_index: dict[int, int | None] = {}
        name_to_index = {pb.name: idx for idx, pb in ordered_pose_bones}

        for bone_index, pose_bone in ordered_pose_bones:
            bone_samples[bone_index] = {
                'name': pose_bone.name,
                'location': [[], [], []],
                'rotation_quaternion': [[], [], [], []],
                'scale': [[], [], []],
            }
            rest_local[bone_index] = pose_bone.bone.matrix_local.copy()
            rest_local_inv[bone_index] = rest_local[bone_index].inverted()
            if pose_bone.parent and pose_bone.parent.name in name_to_index:
                parent_by_index[bone_index] = name_to_index[pose_bone.parent.name]
            else:
                parent_by_index[bone_index] = None

        current_frame = 1.0
        prev_rot: dict[int, Quaternion] = {}
        for frame_index in range(start, end + 1):
            frame = raw[frame_index]
            frame_numbers.append(current_frame)

            # 1) Compute global poses in parent-first order.
            global_mats: dict[int, Matrix] = {}
            for bone_index, pose_bone in ordered_pose_bones:
                if bone_index >= bone_count:
                    global_mats[bone_index] = rest_local[bone_index]
                    continue
                pos = frame['position'][bone_index]
                quat = frame['quaternion'][bone_index]  # [w, x, y, z]

                g_loc = Vector((float(pos[0]), float(pos[1]), float(pos[2])))
                g_rot = Quaternion((float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])))
                if g_rot.magnitude < 1e-8:
                    g_rot = Quaternion((1.0, 0.0, 0.0, 0.0))
                else:
                    g_rot.normalize()

                g_pose = Matrix.LocRotScale(g_loc, g_rot, Vector((1.0, 1.0, 1.0)))
                global_mats[bone_index] = GAME_TO_BLENDER @ g_pose @ GAME_TO_BLENDER_INV

            # 2) Convert global pose to Blender local matrix_basis and record.
            for bone_index, pose_bone in ordered_pose_bones:
                G = global_mats.get(bone_index, rest_local[bone_index])
                pidx = parent_by_index[bone_index]
                if pidx is None or pidx not in global_mats:
                    basis = rest_local_inv[bone_index] @ G
                else:
                    Gp = global_mats[pidx]
                    # matrix = Gp @ (parent_rest_inv @ rest) @ basis
                    basis = (rest_local_inv[pidx] @ rest_local[bone_index]).inverted() @ (Gp.inverted() @ G)

                loc, rot, sca = basis.decompose()
                prev = prev_rot.get(bone_index)
                if prev is not None and prev.dot(rot) < 0.0:
                    rot.negate()
                prev_rot[bone_index] = rot

                samples = bone_samples[bone_index]
                samples['location'][0].append(float(loc.x))
                samples['location'][1].append(float(loc.y))
                samples['location'][2].append(float(loc.z))
                samples['rotation_quaternion'][0].append(float(rot.w))
                samples['rotation_quaternion'][1].append(float(rot.x))
                samples['rotation_quaternion'][2].append(float(rot.y))
                samples['rotation_quaternion'][3].append(float(rot.z))
                samples['scale'][0].append(float(sca.x))
                samples['scale'][1].append(float(sca.y))
                samples['scale'][2].append(float(sca.z))

            current_frame += frame_step

        # Bulk-write fcurves (much faster than keyframe_insert per frame).
        fcurves = self._action_fcurves(action, slot)
        for bone_index, _pose_bone in ordered_pose_bones:
            samples = bone_samples[bone_index]
            bone_name = samples['name']
            base = f'pose.bones["{bone_name}"]'
            self._write_fcurve(fcurves, frame_numbers, samples['location'][0], base + '.location', 0)
            self._write_fcurve(fcurves, frame_numbers, samples['location'][1], base + '.location', 1)
            self._write_fcurve(fcurves, frame_numbers, samples['location'][2], base + '.location', 2)
            self._write_fcurve(fcurves, frame_numbers, samples['rotation_quaternion'][0], base + '.rotation_quaternion', 0)
            self._write_fcurve(fcurves, frame_numbers, samples['rotation_quaternion'][1], base + '.rotation_quaternion', 1)
            self._write_fcurve(fcurves, frame_numbers, samples['rotation_quaternion'][2], base + '.rotation_quaternion', 2)
            self._write_fcurve(fcurves, frame_numbers, samples['rotation_quaternion'][3], base + '.rotation_quaternion', 3)
            self._write_fcurve(fcurves, frame_numbers, samples['scale'][0], base + '.scale', 0)
            self._write_fcurve(fcurves, frame_numbers, samples['scale'][1], base + '.scale', 1)
            self._write_fcurve(fcurves, frame_numbers, samples['scale'][2], base + '.scale', 2)

        if visibility is not None:
            tracks = visibility.tracks_for_clip(clip, start, end, scene_fps)
            visibility.apply(tracks, fcurves, self._write_fcurve)

        frame_end = max(1, int(math.ceil(current_frame - frame_step)))
        action.frame_range = (1, frame_end)
        context.scene.frame_start = 1
        context.scene.frame_end = max(context.scene.frame_end, frame_end)

        # Push to NLA as a strip (like glTF importer), so each action is visible
        # in the NLA editor. Mute tracks to avoid stacking; unmute one to play it.
        track = obj.animation_data.nla_tracks.new()
        track.name = clip.name
        track.mute = True
        try:
            track.strips.new(action.name, 1, action)
        except Exception:
            pass

        # Leave the last imported action active for immediate playback.
        return True

    def _action_fcurves(self, action, slot):
        # Blender 5.x layered actions
        if hasattr(action, 'layers'):
            if len(action.layers) == 0:
                layer = action.layers.new('Layer')
            else:
                layer = action.layers[0]
            if len(layer.strips) == 0:
                strip = layer.strips.new(type='KEYFRAME')
            else:
                strip = layer.strips[0]
            channelbag = strip.channelbag(slot, ensure=True)
            return channelbag.fcurves
        # Legacy actions
        return action.fcurves

    def _write_fcurve(self, fcurves, frames, values, data_path, index,
                      *, interpolation: str = 'LINEAR'):
        if not frames:
            return
        fcu = fcurves.new(data_path=data_path, index=index)
        fcu.keyframe_points.add(len(frames))
        co = [0.0] * (len(frames) * 2)
        co[0::2] = frames
        co[1::2] = values
        fcu.keyframe_points.foreach_set('co', co)
        # Source is frame-sampled; linear keeps it simple and avoids step artifacts.
        for kp in fcu.keyframe_points:
            kp.interpolation = interpolation
        fcu.update()

    def _bone_depth(self, pose_bone: bpy.types.PoseBone) -> int:
        depth = 0
        cur = pose_bone
        while cur.parent is not None:
            depth += 1
            cur = cur.parent
        return depth


class RK_FH_script_import_anim(bpy.types.FileHandler):
    bl_idname = "RK_FH_script_import_anim"
    bl_label = "File handler for rk anim import"
    bl_import_operator = "import_scene.rk_anim_data"
    bl_file_extensions = ".anim"

    @classmethod
    def poll_drop(cls, context):
        return (
            context.region and context.region.type == 'WINDOW' and
            context.area and context.area.type == 'VIEW_3D'
        )
