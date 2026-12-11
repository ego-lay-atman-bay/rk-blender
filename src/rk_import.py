import math
import os
from typing import Literal

import bmesh
import bpy
import mathutils
from bpy.props import StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper
from luna_kit.model import rk
from luna_kit.model.rk import RKModel
from mathutils import Color, Matrix, Vector

# Game -> Blender coordinate remap (matches mesh vertex swizzle: -z, -x, -y).
GAME_TO_BLENDER = Matrix((
    (0.0, 0.0, -1.0, 0.0),
    (-1.0, 0.0, 0.0, 0.0),
    (0.0, -1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))
GAME_TO_BLENDER_INV = GAME_TO_BLENDER.inverted()

from .mane_wave import (
    DEFAULT_HAIR_TIME_SPEED,
    SCROLL_OFFSET_PROPERTY,
    SCROLL_SPEED_PROPERTY,
    add_mane_wave_modifier,
    add_scroll_driver,
    bake_mane_along,
)
from .utils import add_to_vertex_group, pil_to_image


class ImportRKData(Operator, ImportHelper):
    """Import RK files"""
    bl_idname = "import_scene.rk_data"
    bl_label = "Import RK Format"
    filename_ext = ".rk"

    # File browser properties
    # filepath: bpy.types
    filepath: bpy.props.StringProperty(subtype="FILE_PATH", options={'SKIP_SAVE'}) # type: ignore
    directory: bpy.props.StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE', 'HIDDEN'}) # type: ignore
    files: bpy.props.CollectionProperty(
        type = bpy.types.OperatorFileListElement,
        options={'SKIP_SAVE', 'HIDDEN'},
    ) # type: ignore

    shader_method: bpy.props.EnumProperty(
        items = [
            ('bsdf', 'Normal', 'Normal PrincipleBSDF shader (good for exporting textures).'),
            ('unlit', 'Unlit', 'Use unlit lighting shader (harder to export textures, but better rendering).')
        ],
        name = 'Shader method',
        default = 'unlit',
    ) # type: ignore
    
    eyes_state: bpy.props.EnumProperty(
        name = 'Eyes state',
        items = [
            ('NONE', 'None', 'Show all eyes'),
            ('OPEN', 'Open', 'Only show open eyes'),
            ('SHUT', 'Shut', 'Only show shut eyes'),
            ('HAPPY', 'Happy', 'Only show happy eyes'),
            ('FROWN', 'Frown', 'Only show frown eyes'),
        ],
        default = 'NONE',
    )
    
    enable_costume: bpy.props.BoolProperty(
        name = 'Import costume?',
        default = False,
    ) # type: ignore
    costume_head: bpy.props.StringProperty(
        name = 'Costume head',
        default = '',
    ) # type: ignore
    costume_body: bpy.props.StringProperty(
        name = 'Costume body',
        default = '',
    ) # type: ignore
    costume_tail: bpy.props.StringProperty(
        name = 'Costume tail',
        default = '',
    ) # type: ignore
    
    texture_suffix: bpy.props.StringProperty(
        name = 'Texture suffix',
        default = '',
    ) # type: ignore

    filter_glob: bpy.props.StringProperty(
        default="*.rk",
        options={'HIDDEN'},
        maxlen=255,  # Max internal buffer length, longer would be clamped.
    ) # type: ignore
    
    # @classmethod
    # def poll(cls, context):
    #     return (context.area and context.area.type == "VIEW_3D")

    def execute(self, context: bpy.types.Context):
        # This is where the file reading logic will go
        print({'INFO'}, f"Importing {self.filepath}")
        print({'INFO'}, f"Directory {self.directory}")
        print({'INFO'}, f'files: {[file.name for file in self.files]}')

        files = [self.filepath]
        
        if not self.directory:
            if not self.filepath:
                return {'CANCELLED'}
        else:
            if self.files:
                files = [os.path.join(self.directory, file.name) for file in self.files]
            
        
        for file in files:
            self.import_rk_file(file, context)
            
        # self.import_rk_file(self.filepath, context)
        return {'FINISHED'}

    def invoke(self, context, event):
        return self.invoke_popup(context)
        # if self.filepath:
        #     return self.execute(context)
        # context.window_manager.fileselect_add(self)
        # return {'RUNNING_MODAL'}
    
    def draw(self, context) -> None:
        scene = context.scene
        layout = self.layout
        if layout is None:
            return
        
        col = layout.column(align=True)

        col.prop(self, 'shader_method')
        col.prop(self, 'texture_suffix')
        col.prop(self, 'eyes_state')

        costume_title, costume_body = col.panel_prop(self, 'enable_costume')

        costume_title.prop(self, 'enable_costume')

        if costume_body is not None:
            costume_body.enabled = self.enable_costume

            costume_body.prop(self, 'costume_head')
            costume_body.prop(self, 'costume_body')
            costume_body.prop(self, 'costume_tail')

            costume_body.prop(self, 'costume')
        


    def import_rk_file(self, filename: str, context: bpy.types.Context):
        collection = context.collection

        rk_model = RKModel(filename)

        armature = bpy.data.armatures.new(rk_model.name)
        model = bpy.data.objects.new(rk_model.name, armature)
        model['rk_model_stem'] = os.path.splitext(os.path.basename(filename))[0]

        self.report({'INFO'}, f'name: {rk_model.name}')

        # model.name = rk_model.name
        collection.objects.link(model)
        
        materials: dict[str, bpy.types.Material] = {}
        mesh_objects: list[tuple[bpy.types.Object, rk.Mesh]] = []

        for rk_mesh in rk_model.meshes:
            if (self.enable_costume and 'eye' not in rk_mesh.name):
                if rk_mesh.name not in [self.costume_head, self.costume_body, self.costume_tail]:
                    print(f'skipping: {rk_mesh.name}')
                    continue
                
            
            self.report({'INFO'}, f'loading mesh: {rk_mesh.name}')
            mesh = bpy.data.meshes.new(rk_mesh.name)
            obj = bpy.data.objects.new(mesh.name, mesh)
            obj['rk_mesh_name'] = rk_mesh.name
            mesh_objects.append((obj, rk_mesh))
            obj.parent = model
            modifier = obj.modifiers.new('Armature', 'ARMATURE')
            modifier.object = model
            collection.objects.link(obj)

            context.view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode = 'EDIT')
            bm = bmesh.from_edit_mesh(obj.data)

            print(f'shader method: {self.shader_method}')
            
            if rk_mesh.material not in materials:
                material = self.create_material(
                    rk_model.materials[rk_mesh.material_index],
                    self.shader_method,
                )
                
                materials[rk_mesh.material] = material
                obj.data.materials.append(material)

            self.mesh_add_faces(
                obj,
                bm,
                rk_mesh,
                rk_model,
            )

            # mesh.update()
            bmesh.update_edit_mesh(obj.data)
            bpy.ops.object.mode_set(mode = 'OBJECT')

            if self.eyes_state and self.eyes_state != 'NONE':
                if rk_mesh.name.endswith('eyes_open'):
                    obj.hide_set(self.eyes_state != 'OPEN')
                    obj.hide_render = self.eyes_state != 'OPEN'

                if rk_mesh.name.endswith('eyes_shut'):
                    obj.hide_set(self.eyes_state != 'SHUT')
                    obj.hide_render = self.eyes_state != 'SHUT'

                if rk_mesh.name.endswith('eyes_frown'):
                    obj.hide_set(self.eyes_state != 'FROWN')
                    obj.hide_render = self.eyes_state != 'FROWN'

                if rk_mesh.name.endswith('eyes_happy'):
                    obj.hide_set(self.eyes_state != 'HAPPY')
                    obj.hide_render = self.eyes_state != 'HAPPY'


            # observing the game, you can see that they're not smooth shaded
            # mesh.shade_smooth()


        context.view_layer.objects.active = model
        bpy.ops.object.mode_set(mode = 'EDIT')
        bones: dict[int, tuple[bpy.types.EditBone, rk.Bone]] = {}

        for rk_bone in rk_model.bones:
            bone = armature.edit_bones.new(rk_bone.name)
            # Convert RK bind matrix (game space) into the same Blender-space
            # coordinate system used for mesh vertices (-z, -x, -y).
            bind = GAME_TO_BLENDER @ Matrix(rk_bone.matrix_4x4.tolist()) @ GAME_TO_BLENDER_INV

            # The RK bind matrix is a bone-to-model transform. Use it as the
            # armature-space rest pose so bone orientation (roll/axes) matches
            # the original skeleton; this is required for correct skinning and
            # for applying global-space animation poses.
            pos = bind.to_translation()
            y_axis = bind.col[1].xyz
            z_axis = bind.col[2].xyz
            if y_axis.length < 1e-6:
                y_axis = bind.col[0].xyz.cross(z_axis)
            if y_axis.length < 1e-6:
                y_axis = Vector((0.0, 1.0, 0.0))
            if z_axis.length < 1e-6:
                z_axis = Vector((0.0, 0.0, 1.0))

            bone.head = pos
            # Use a fixed display length; orientation/roll still come from the bind matrix.
            bone.tail = pos + y_axis.normalized() * 10.0
            bone.align_roll(z_axis)

            bone['rk_index'] = rk_bone.index

            for child in model.children:
                if child.type == 'MESH':
                    child.vertex_groups.new(name = rk_bone.name)

            bones[rk_bone.index] = bone, rk_bone

        for bone, rk_bone in bones.values():
            if rk_bone.parentIndex > -1:
                bone.parent = bones[rk_bone.parentIndex][0]

        bpy.ops.object.mode_set(mode = 'OBJECT')

        for child in model.children:
            if child.type == 'MESH':
                for vert, rk_vert in zip(child.data.vertices, rk_model.verts):
                    rk_vert = rk_model.verts[vert.index]
                    if len(rk_model.bones):
                        for bone_info in rk_vert.bones:
                            add_to_vertex_group(
                                child,
                                rk_model.bones[bone_info.bone],
                                bone_info.weight,
                                vert,
                            )
                        # add_to_vertex_group(
                        #     child,
                        #     rk_model.bones[rk_vert.bones[1].bone],
                        #     rk_vert.bones[1].weight,
                        #     vert,
                        # )

        # The mane wave shader derives its influence from the pelvis/head skin
        # weights.  Bake that value once so Geometry Nodes can read it without
        # relying on vertex groups.
        for child, rk_mesh in mesh_objects:
            rk_material = rk_model.materials[rk_mesh.material_index]
            if rk_material.properties.Shader != 'rkponyhair0':
                continue

            material = materials.get(rk_mesh.material)
            if material is None:
                continue

            bake_mane_along(child, rk_model)
            add_mane_wave_modifier(child, material)

        # model.rotation_euler[0] = math.radians(-90)
        model.scale = Vector([0.1, 0.1, 0.1])

        model.select_set(True)

    def create_material(
        self,
        rk_material: rk.Material,
        method: Literal['bsdf', 'unlit'],
    ):
        material = bpy.data.materials.get(rk_material.name)
        if material is None:
            material = bpy.data.materials.new(rk_material.name)
        if bpy.app.version[0] < 5:
            # use_nodes was deprecated in 5.0
            material.use_nodes = True
        
        if material.node_tree:
            print('creating material nodes')
            material.node_tree.nodes.clear()
            material.node_tree.links.clear()

            nodes = material.node_tree.nodes
            links = material.node_tree.links

            output: bpy.types.ShaderNodeOutputMaterial = nodes.new(type = 'ShaderNodeOutputMaterial')

            texture_node: bpy.types.ShaderNodeTexImage = nodes.new(type = 'ShaderNodeTexImage')
            image = rk_material.properties.image(self.texture_suffix)
            if image is not None:
                texture_node.image = pil_to_image(
                    image,
                    rk_material.name,
                    # flip_vertical = True,
                    alpha = True,
                )
            
            
            if rk_material.properties.Shader == 'rkponyhair0':
                uv_map_node: bpy.types.ShaderNodeUVMap = nodes.new("ShaderNodeUVMap")
                uv_map_node.location = Vector((-940.0, 315.0))

                mapping_node: bpy.types.ShaderNodeMapping = nodes.new("ShaderNodeMapping")
                mapping_node.location = Vector((-695.0, 360.0))

                links.new(uv_map_node.outputs[0], mapping_node.inputs[0])
                links.new(mapping_node.outputs[0], texture_node.inputs[0])

                # Custom properties on the material so the user can tweak the
                # animation in the UI (Material Properties > Custom Properties).
                # Only seed them the first time - don't stomp values the user
                # already tweaked if they re-import over an existing material.
                #
                # In the game, RKUserVector0.x advances by the game object's
                # UserVectorSpeed (0.15 for Celestia/Luna/Future Twilight), and
                # UserVector0_0 is the material's phase offset, not a speed.
                if SCROLL_SPEED_PROPERTY not in material:
                    material[SCROLL_SPEED_PROPERTY] = DEFAULT_HAIR_TIME_SPEED
                    material.id_properties_ui(SCROLL_SPEED_PROPERTY).update(
                        description = "Hair animation speed (game user-vector units per second)",
                        soft_min = -2.0,
                        soft_max = 2.0,
                    )

                if SCROLL_OFFSET_PROPERTY not in material:
                    material[SCROLL_OFFSET_PROPERTY] = rk_material.properties.UserVector0_0
                    material.id_properties_ui(SCROLL_OFFSET_PROPERTY).update(
                        description = "Hair animation phase offset",
                        soft_min = -10.0,
                        soft_max = 10.0,
                    )

                add_scroll_driver(mapping_node, material)
            
            match method:
                case 'unlit':
                    output.location = Vector((490.0, 290.0))
                    texture_node.location = Vector((-440.0, 380.0))
                    
                    # light_path: bpy.types.ShaderNodeLightPath = nodes.new(type = 'ShaderNodeLightPath')
                    # light_path.location = Vector((10.0, 600.0))

                    geometry: bpy.types.ShaderNodeNewGeometry = nodes.new(type = 'ShaderNodeNewGeometry')
                    geometry.location = Vector((-400, 620))

                    bakcface_flip: bpy.types.ShaderNodeMath = nodes.new(type = 'ShaderNodeMath')
                    bakcface_flip.operation = 'SUBTRACT'
                    bakcface_flip.location = Vector((-155, 550))

                    bakcface_mask: bpy.types.ShaderNodeMath = nodes.new(type = 'ShaderNodeMath')
                    bakcface_mask.operation = 'MULTIPLY'
                    bakcface_mask.location = Vector((45, 455))


                    transparent_bsdf: bpy.types.ShaderNodeBsdfTransparent = nodes.new(type = 'ShaderNodeBsdfTransparent')
                    transparent_bsdf.location = Vector((10.0, 240.0))
                    transparent_bsdf.color = Color((255, 255, 255))
                    
                    emission: bpy.types.ShaderNodeEmission = nodes.new(type = 'ShaderNodeEmission')
                    emission.location = Vector((10.0, 126.0))
                    
                    links.new(texture_node.outputs[0], emission.inputs[0])
                    
                    mix_shader: bpy.types.ShaderNodeMixShader = nodes.new(type = 'ShaderNodeMixShader')
                    mix_shader.location = Vector((260.0, 320.0))
                    
                    # links.new(light_path.outputs[0], mix_shader.inputs[0])
                    bakcface_flip.inputs[0].default_value = 1
                    links.new(geometry.outputs[6], bakcface_flip.inputs[1])

                    links.new(bakcface_flip.outputs[0], bakcface_mask.inputs[0])
                    links.new(texture_node.outputs[1], bakcface_mask.inputs[1])

                    links.new(bakcface_mask.outputs[0], mix_shader.inputs[0])
                    links.new(transparent_bsdf.outputs[0], mix_shader.inputs[1])
                    links.new(emission.outputs[0], mix_shader.inputs[2])
                    
                    links.new(mix_shader.outputs[0], output.inputs[0])
                case 'bsdf':
                    output.location = Vector((300.0, 300.0))
                    texture_node.location = Vector((-300.0, 300.0))
                    
                    principled_bsdf: bpy.types.ShaderNodeBsdfPrincipled = nodes.new(type = 'ShaderNodeBsdfPrincipled')
                    principled_bsdf.location = Vector((0.0, 300.0))
                    principled_bsdf.inputs[2].default_value = 1

                    links.new(texture_node.outputs[0], principled_bsdf.inputs[0])
                    links.new(texture_node.outputs[1], principled_bsdf.inputs[4])
                    links.new(principled_bsdf.outputs[0], output.inputs[0])
                case _:
                    raise ValueError(f'Unknown shader method: {method}')


            if rk_material.properties.Cull:
                material.use_backface_culling = True
            if rk_material.properties.ClampMode:
                if rk_material.properties.ClampMode == 'RK_CLAMP':
                    texture_node.extension = 'EXTEND'
                elif rk_material.properties.ClampMode == 'RK_REPEAT':
                    texture_node.extension = 'REPEAT'


        return material

    def mesh_add_faces(
        self,
        obj: bpy.types.Object,
        bm: bmesh.types.BMesh,
        rk_mesh: rk.Mesh,
        rk_model: rk.RKModel,
    ):

        # add vertices and uvs before creating the new face
        def add_vert(rk_vert: rk.Vert):
            vert = bm.verts.new((
                -rk_vert.pos.z,
                -rk_vert.pos.x,
                -rk_vert.pos.y,
            ))
            return vert

        for rk_vert in rk_model.verts:
            add_vert(rk_vert)

        bm.verts.index_update()
        bm.verts.ensure_lookup_table()
        # add uvs to the new face
        uv_layer = bm.loops.layers.uv.verify()
        # bm.faces.layers.tex.verify()

        # bm.verts.ensure_lookup_table()
        for i, rk_tri in enumerate(rk_mesh.triangles):
            rk_tri_verts = (
                rk_model.verts[rk_tri.x],
                rk_model.verts[rk_tri.y],
                rk_model.verts[rk_tri.z],
            )

            try:
                face = bm.faces.new((
                    bm.verts[rk_tri.x],
                    bm.verts[rk_tri.y],
                    bm.verts[rk_tri.z],
                ))
            except ValueError:
                rk_model.verts.append(rk_model.verts[rk_tri.x])
                rk_model.verts.append(rk_model.verts[rk_tri.y])
                rk_model.verts.append(rk_model.verts[rk_tri.z])

                face = bm.faces.new((
                    add_vert(rk_model.verts[rk_tri.x]),
                    add_vert(rk_model.verts[rk_tri.y]),
                    add_vert(rk_model.verts[rk_tri.z]),
                ))
                bm.verts.index_update()
                bm.verts.ensure_lookup_table()


            for l, loop in enumerate(face.loops):
                uv = loop[uv_layer].uv
                uv[0] = rk_tri_verts[l].u
                uv[1] = rk_tri_verts[l].v


            # assign material
            try:
                material_names = [m.name for m in obj.data.materials]
                material_id = material_names.index(rk_mesh.material)
            except ValueError:
                obj.data.materials.append(bpy.data.materials[rk_mesh.material])
                material_id = len(obj.data.materials) - 1

            face.material_index = material_id

class RK_FH_script_import(bpy.types.FileHandler):
    bl_idname = "RK_FH_script_import"
    bl_label = "File handler for rk import"
    bl_import_operator = "import_scene.rk_data"
    bl_file_extensions = ".rk"

    @classmethod
    def poll_drop(cls, context):
        return (
            context.region and context.region.type == 'WINDOW' and
            context.area and context.area.type == 'VIEW_3D'
        )
