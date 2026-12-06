import math
from pathlib import Path

import bpy
from bpy.props import StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper
from luna_kit.model.anim import Anim, Animation
from mathutils import Matrix, Quaternion, Vector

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

    filepath: StringProperty(subtype="FILE_PATH")  # type: ignore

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

    @classmethod
    def poll(cls, context):
        return bpy.context.preferences.view.show_developer_ui

    def execute(self, context: bpy.types.Context):
        self.report({'INFO'}, f"Importing {self.filepath}")
        obj = context.object
        if obj is None or obj.type != 'ARMATURE':
            self.report({'ERROR'}, 'Select an armature object to apply the animation to')
            return {'CANCELLED'}
        self.import_anim_file(self.filepath, context, obj)
        return {'FINISHED'}

    def import_anim_file(self, filename: str, context: bpy.types.Context, obj: bpy.types.Object):
        anim_path = Path(filename)
        csv_path = anim_path.with_suffix('.csv')
        rk_anim = Anim(filename, csv_file=str(csv_path) if csv_path.is_file() else None)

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

        imported = 0
        for clip in animations:
            if self._import_clip(context, obj, rk_anim, clip, pose_bones_by_index):
                imported += 1

        self.report({'INFO'}, f'Imported {imported} animation(s)')

    def _import_clip(self, context, obj, rk_anim, clip, pose_bones_by_index):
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

    def _write_fcurve(self, fcurves, frames, values, data_path, index):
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
            kp.interpolation = 'LINEAR'
        fcu.update()

    def _bone_depth(self, pose_bone: bpy.types.PoseBone) -> int:
        depth = 0
        cur = pose_bone
        while cur.parent is not None:
            depth += 1
            cur = cur.parent
        return depth
