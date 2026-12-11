# context.area: FILE_BROWSER
bl_info = {
    "name": "RK file importer",
    "blender": (5, 1, 0),
    "category": "Import-Export",
}

import bpy

from .anim_import import ImportRKAnimData, RK_FH_script_import_anim
from .rk_import import ImportRKData, RK_FH_script_import
from .turnaround_driver import RK_OT_add_turnaround_driver
from .fit_camera import RK_OT_fit_camera
from .set_scroll_frames import RK_OT_set_uv_scroll_frames
from .setup_renderer import RK_OT_setup_renderer
from .visibility import (
    EYE_MODE_INDEX,
    EYE_MODES,
    register_driver_functions,
    register_eye_properties,
    unregister_driver_functions,
    unregister_eye_properties,
)


def _current_eye_state(obj: bpy.types.Object) -> int:
    """Read the evaluated eye state from armature data (or object fallback)."""
    source = obj.data if obj.data is not None and 'current_eye_state' in obj.data else obj
    return int(source.get('current_eye_state', EYE_MODE_INDEX['Open']))


class RK_PT_RK_sidebar(bpy.types.Panel):
    bl_label = "RK Tools"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RK Tools"
 
    def draw(self, context):
        layout = self.layout
        scene: bpy.types.Scene = context.scene

        layout.use_property_split = True

        if layout is None:
            return
 
        col = layout.column(align=True)
        col.operator(RK_OT_add_turnaround_driver.bl_idname, icon='DRIVER')
 
        col = layout.column(align=True)
        op = col.operator(RK_OT_fit_camera.bl_idname, icon='CAMERA_DATA')
        col.prop(scene, "rk_turnaround_margin", text = 'Fit Margin')
        op.margin = scene.rk_turnaround_margin

        col = layout.column(align = True)
        op = col.operator(RK_OT_set_uv_scroll_frames.bl_idname)
        col.prop(scene, 'rk_uv_cycles', text = 'Cycles')
        op.cycles = scene.rk_uv_cycles

        col = layout.column(align = True)
        col.operator(RK_OT_setup_renderer.bl_idname)

        obj = context.object
        settings = getattr(obj, 'rk_eye', None) if obj is not None else None
        if settings is not None and settings.enabled:
            current = _current_eye_state(obj)
            col = layout.column(align=True)
            col.label(text="Eyes")
            col.prop(settings, 'state', text='State')
            col.prop(settings, 'blink_enabled', text='Blink Enabled')
            col.label(text=f"Current: {EYE_MODES[current]}")
            col.prop(settings, 'blink_seed', text='Blink Seed')


class RK_PT_eye_settings(bpy.types.Panel):
    bl_label = "RK Eyes"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        if obj is None or obj.type != 'ARMATURE':
            return False
        settings = getattr(obj, 'rk_eye', None)
        return settings is not None and settings.enabled

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        obj = context.object
        settings = obj.rk_eye
        current = _current_eye_state(obj)
        layout.prop(settings, 'state')
        layout.prop(settings, 'blink_enabled')
        layout.label(text=f"Current: {EYE_MODES[current]}")
        layout.prop(settings, 'blink_seed')


# Only needed if you want to add into a dynamic menu.
def menu_func_import(self, context: bpy.types.Context):
    self.layout.operator(ImportRKData.bl_idname, text="Import RK File")
    self.layout.operator(ImportRKAnimData.bl_idname, text="Import RK .anim File")


classes = [
    ImportRKData,
    RK_FH_script_import,
    ImportRKAnimData,
    RK_FH_script_import_anim,
    RK_OT_add_turnaround_driver,
    RK_OT_fit_camera,
    RK_OT_set_uv_scroll_frames,
    RK_PT_RK_sidebar,
    RK_PT_eye_settings,
    RK_OT_setup_renderer,
]


@bpy.app.handlers.persistent
def _reload_driver_functions(*_args):
    register_eye_properties()
    register_driver_functions()


# Register and add to the "file selector" menu (required to use F3 search "Text Import Operator" for quick access).
def register():
    register_eye_properties()
    register_driver_functions()
    if _reload_driver_functions not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_reload_driver_functions)

    for c in classes:
        bpy.utils.register_class(c)
    
    bpy.types.Scene.rk_turnaround_margin = bpy.props.FloatProperty(
        name = "Margin",
        default = 0.5,
        min = -10.0,
        max = 10.0,
        options = set(),
    )
    bpy.types.Scene.rk_uv_cycles = bpy.props.FloatProperty(
        name = "Total cycles",
        default = 2.0,
        min = 0.1,
        description = "Total number of full cycles",
        options = set(),
    )
    
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)


def unregister():
    if _reload_driver_functions in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_reload_driver_functions)

    for c in classes:
        bpy.utils.unregister_class(c)
    
    del bpy.types.Scene.rk_turnaround_margin
    del bpy.types.Scene.rk_uv_cycles

    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    unregister_driver_functions()
    unregister_eye_properties()


if __name__ == "__main__":
    register()
