import bpy
import math

from .mane_wave import SCROLL_SPEED_PROPERTY

class RK_OT_set_uv_scroll_frames(bpy.types.Operator):
    bl_idname = "rk.set_uv_scroll_frames"
    bl_label = "Fit scrolling textures"
    bl_description = 'Set end frames to perfectly loop scrolling textures'
    bl_options = {'REGISTER', 'UNDO'}
 
    cycles: bpy.props.FloatProperty(
        name = "Total cycles",
        default = 2.0,
        min = 0.1,
        description = "Total number of full cycles",
    )
 
    @classmethod
    def poll(cls, context):
        if context.active_object is None:
            cls.poll_message_set("No object is selected")
            return False

        materials = [
            material
            for child in [context.active_object, *context.active_object.children_recursive]
            for material in getattr(child.data, 'materials', [])
            if SCROLL_SPEED_PROPERTY in material
        ]

        if not len(materials):
            cls.poll_message_set("No scrolling materials found")
            return False

        return True
 
    def execute(self, context):
        obj = context.active_object

        if obj is None:
            self.report({'ERROR'}, "No objects")
            return {'CANCELLED'}
        
        materials = [
            material
            for child in [context.active_object, *context.active_object.children_recursive]
            for material in getattr(child.data, 'materials', [])
            if SCROLL_SPEED_PROPERTY in material
        ]
        if len(materials) == 0:
            self.report({'ERROR'}, "No objects with scrolling texture")
            return {'CANCELED'}
        
        scene: bpy.types.Scene = context.scene
        fps = scene.render.fps / scene.render.fps_base

        all_total_frames: list[float] = []

        for material in materials:
            if SCROLL_SPEED_PROPERTY not in material:
                continue
            
            speed: float = material[SCROLL_SPEED_PROPERTY]
            if speed == 0:
                continue

            # The user-vector time advances by `speed` per second.  One full
            # texture repeat (and one full mane-wave loop) takes 1 / speed
            # seconds.
            frames = round(fps / abs(speed))
            all_total_frames.append(frames)
        
        if not len(all_total_frames):
            return {'CANCELED'}
        
        total_frames = round(math.lcm(*all_total_frames) * self.cycles)

        scene.frame_end = total_frames
        scene.frame_preview_end = total_frames
 
        self.report({'INFO'}, f"Set frames to {total_frames} frames")
        return {'FINISHED'}
