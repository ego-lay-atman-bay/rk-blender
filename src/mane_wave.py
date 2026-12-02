"""
Reproduction of the ``rkponyhair0`` vertex-shader mane deformation.

The game shader (11.6.0o) deforms the hair in rest space before skinning:

    alongMane    = clamp((1 - rootWeight) * 4/3, 0, 1)
    envelope     = alongMane^2 * (3 - 2 * alongMane)
    clockPhase   = 2*pi * hairTime
    waveCoord    = dot(position, travelAxis) / wavelength
    lag          = 2*pi * waveCoord
    phase        = clockPhase * speed - lag
    ...

``hairTime`` is the game's ``RKUserVector0.x`` value.  It is driven by the
``UserVectorSpeed`` (0.15 for Celestia/Luna/Future Twilight) and the material's
``UserVector0_0`` phase offset.  The same value drives the UV scroll.

Blender's conversion of game coordinates is
``(x, y, z) -> (-z, -x, -y)``, so in Blender local space:

    forward  = (-1, 0, 0)
    travel   = ( 0, 0, 1)
    curl     = ( 0, 0,-1)

The mesh is stored in game units and the armature object is scaled to 0.1,
therefore the 15.0 shader amplitude is used unchanged in local space.
"""

from __future__ import annotations

import math

import bpy
from mathutils import Vector

MANE_ALONG_ATTRIBUTE = "mane_along"
MANE_WAVE_GROUP_NAME = "RK Mane Wave"
MANE_WAVE_VERSION = 1
MANE_WAVE_MODIFIER_NAME = "RK Mane Wave"

ROOT_BONE_INDICES = (13, 15)  # pelvis and head, as hard-coded in the shader

TAU = math.tau

# Shader constants (MANE_* defines)
MANE_AMPLITUDE = 15.0
MANE_SPEED = 2.0
MANE_WAVELENGTH = 100.0
MANE_TIP_WAVE_SCALE = 1.85
MANE_FOLLOW_THROUGH = 0.35
MANE_SLOW_SWAY = 0.18
MANE_CURL_AMOUNT = 0.20

# GameObject data: UserVectorSpeed="0.15"
DEFAULT_HAIR_TIME_SPEED = 0.15

# Material custom properties shared by the UV driver and the geometry driver.
SCROLL_SPEED_PROPERTY = "uv_scroll_speed"
SCROLL_OFFSET_PROPERTY = "uv_scroll_offset"


def _interface_input_id(node_group: bpy.types.GeometryNodeTree, name: str) -> str:
    for item in node_group.interface.items_tree:
        if (
            getattr(item, "in_out", None) == "INPUT"
            and item.name == name
        ):
            return item.identifier
    raise KeyError(f"Node group {node_group.name!r} has no input named {name!r}")


def _modifier_input(modifier: bpy.types.NodesModifier, identifier: str):
    # Blender 5.3 replaced the old ID-property modifier inputs with a struct.
    properties = getattr(modifier, "properties", None)
    if properties is not None and hasattr(properties, "inputs"):
        return getattr(properties.inputs, identifier)
    return None


def set_modifier_input(
    modifier: bpy.types.NodesModifier,
    name: str,
    value,
):
    identifier = _interface_input_id(modifier.node_group, name)
    socket = _modifier_input(modifier, identifier)
    if socket is not None:
        socket.value = value
    else:
        modifier[identifier] = value


def _add_driver_variable(
    driver: bpy.types.Driver,
    name: str,
    id_type: str,
    id_block: bpy.types.ID,
    data_path: str,
):
    variable = driver.variables.new()
    variable.name = name
    variable.type = "SINGLE_PROP"
    variable.targets[0].id_type = id_type
    variable.targets[0].id = id_block
    variable.targets[0].data_path = data_path


def _add_time_driver_common(
    fcurve: bpy.types.FCurve,
    material: bpy.types.Material,
    expression: str,
):
    driver = fcurve.driver
    driver.type = "SCRIPTED"
    driver.expression = expression

    for existing in list(driver.variables):
        driver.variables.remove(existing)

    scene = bpy.context.scene

    _add_driver_variable(driver, "fps", "SCENE", scene, "render.fps")
    _add_driver_variable(driver, "fps_base", "SCENE", scene, "render.fps_base")
    _add_driver_variable(
        driver,
        "speed",
        "MATERIAL",
        material,
        f'["{SCROLL_SPEED_PROPERTY}"]',
    )
    _add_driver_variable(
        driver,
        "offset",
        "MATERIAL",
        material,
        f'["{SCROLL_OFFSET_PROPERTY}"]',
    )


def add_scroll_driver(
    mapping_node: bpy.types.ShaderNodeMapping,
    material: bpy.types.Material,
):
    """Drive the UV Mapping node with the game's user-vector time.

    The shader does ``uv0.y -= hairTime``.  A Mapping node adds its location
    to the UV, so the offset handed to it is ``-hairTime``.
    """
    fcurve = mapping_node.inputs[1].driver_add("default_value", 1)
    _add_time_driver_common(
        fcurve,
        material,
        "-((frame / (fps / fps_base)) * speed + offset)",
    )


def add_hair_time_driver(
    modifier: bpy.types.NodesModifier,
    material: bpy.types.Material,
):
    identifier = _interface_input_id(modifier.node_group, "Hair Time")
    socket = _modifier_input(modifier, identifier)
    if socket is not None:
        fcurve = socket.driver_add("value")
    else:
        fcurve = modifier.driver_add(f'["{identifier}"]')

    _add_time_driver_common(
        fcurve,
        material,
        "(frame / (fps / fps_base)) * speed + offset",
    )


def _math(
    nodes: bpy.types.Nodes,
    links: bpy.types.NodeLinks,
    operation: str,
    a,
    b = None,
    c = None,
    label: str = "",
):
    node = nodes.new("ShaderNodeMath")
    node.operation = operation
    node.label = label
    for index, value in enumerate((a, b, c)):
        if value is None:
            continue
        if isinstance(value, (int, float)):
            node.inputs[index].default_value = float(value)
        else:
            links.new(value, node.inputs[index])
    return node.outputs[0]


def _vector_math(
    nodes: bpy.types.Nodes,
    links: bpy.types.NodeLinks,
    operation: str,
    a,
    b = None,
    label: str = "",
):
    node = nodes.new("ShaderNodeVectorMath")
    node.operation = operation
    node.label = label

    if operation == "SCALE":
        # SCALE uses Vector (0) and Scale (3); the second/third vector
        # sockets are disabled.
        targets = ((0, a), (3, b))
    else:
        targets = ((0, a), (1, b))

    for index, value in targets:
        if value is None:
            continue
        if isinstance(value, (tuple, list)):
            node.inputs[index].default_value = Vector(value)
        else:
            links.new(value, node.inputs[index])
    return node.outputs[0]


def _combine(nodes, links, x, y, z):
    node = nodes.new("ShaderNodeCombineXYZ")
    for index, value in enumerate((x, y, z)):
        if isinstance(value, (int, float)):
            node.inputs[index].default_value = float(value)
        else:
            links.new(value, node.inputs[index])
    return node.outputs[0]


def _build_mane_wave_group() -> bpy.types.GeometryNodeTree:
    node_group = bpy.data.node_groups.new(MANE_WAVE_GROUP_NAME, "GeometryNodeTree")
    node_group["rk_mane_wave_version"] = MANE_WAVE_VERSION

    node_group.interface.new_socket(
        "Geometry",
        in_out="INPUT",
        socket_type="NodeSocketGeometry",
    )

    inputs = {
        "Hair Time": 0.0,
        "Amplitude": MANE_AMPLITUDE,
        "Wave Speed": MANE_SPEED,
        "Wavelength": MANE_WAVELENGTH,
        "Tip Wave Scale": MANE_TIP_WAVE_SCALE,
        "Follow Through": MANE_FOLLOW_THROUGH,
        "Slow Sway": MANE_SLOW_SWAY,
        "Curl Amount": MANE_CURL_AMOUNT,
    }
    for name, default in inputs.items():
        socket = node_group.interface.new_socket(
            name,
            in_out="INPUT",
            socket_type="NodeSocketFloat",
        )
        socket.default_value = default

    node_group.interface.new_socket(
        "Geometry",
        in_out="OUTPUT",
        socket_type="NodeSocketGeometry",
    )

    nodes = node_group.nodes
    links = node_group.links

    group_input = nodes.new("NodeGroupInput")
    group_input.location = (-1800, 0)
    group_output = nodes.new("NodeGroupOutput")
    group_output.location = (1400, 0)

    hair_time = group_input.outputs["Hair Time"]
    amplitude = group_input.outputs["Amplitude"]
    wave_speed = group_input.outputs["Wave Speed"]
    wavelength = group_input.outputs["Wavelength"]
    tip_wave_scale = group_input.outputs["Tip Wave Scale"]
    follow_through = group_input.outputs["Follow Through"]
    slow_sway = group_input.outputs["Slow Sway"]
    curl_amount = group_input.outputs["Curl Amount"]

    named_attribute = nodes.new("GeometryNodeInputNamedAttribute")
    named_attribute.data_type = "FLOAT"
    named_attribute.inputs["Name"].default_value = MANE_ALONG_ATTRIBUTE
    named_attribute.location = (-1550, -220)
    along_mane = named_attribute.outputs["Attribute"]

    position = nodes.new("GeometryNodeInputPosition")
    position.location = (-1550, -420)
    separate_position = nodes.new("ShaderNodeSeparateXYZ")
    separate_position.location = (-1350, -420)
    links.new(position.outputs[0], separate_position.inputs[0])

    # alongMane, envelope
    along_squared = _math(
        nodes, links, "MULTIPLY", along_mane, along_mane, label="along^2"
    )
    twice_along = _math(
        nodes, links, "MULTIPLY", along_mane, 2.0, label="2*along"
    )
    three_minus_twice = _math(
        nodes, links, "SUBTRACT", 3.0, twice_along, label="3-2*along"
    )
    envelope = _math(
        nodes, links, "MULTIPLY", along_squared, three_minus_twice, label="envelope"
    )

    # clockPhase, wave coordinate and lag
    clock_phase = _math(
        nodes, links, "MULTIPLY", hair_time, TAU, label="clockPhase"
    )
    wave_coordinate = _math(
        nodes, links, "DIVIDE", separate_position.outputs["Z"], wavelength,
        label="waveCoordinate",
    )
    lag = _math(nodes, links, "MULTIPLY", wave_coordinate, TAU, label="lag")

    # primary wave
    phase = _math(
        nodes,
        links,
        "SUBTRACT",
        _math(nodes, links, "MULTIPLY", clock_phase, wave_speed, label="clock*speed"),
        lag,
        label="phase",
    )
    primary = _math(nodes, links, "SINE", phase, label="primary")
    cos_phase = _math(nodes, links, "COSINE", phase, label="cos(phase)")

    # follow-through wave
    follow_weight = _math(
        nodes, links, "MULTIPLY", follow_through, along_squared,
        label="followWeight",
    )
    speed_plus_one = _math(
        nodes, links, "ADD", wave_speed, 1.0, label="speed+1"
    )
    tip_phase = _math(
        nodes,
        links,
        "SUBTRACT",
        _math(
            nodes,
            links,
            "SUBTRACT",
            _math(nodes, links, "MULTIPLY", clock_phase, speed_plus_one),
            _math(nodes, links, "MULTIPLY", lag, tip_wave_scale),
        ),
        0.65,
        label="tipPhase",
    )
    follow = _math(nodes, links, "SINE", tip_phase, label="follow")
    cos_tip = _math(nodes, links, "COSINE", tip_phase, label="cos(tipPhase)")

    # slow sway
    sway_phase = _math(
        nodes,
        links,
        "ADD",
        _math(
            nodes,
            links,
            "SUBTRACT",
            clock_phase,
            _math(nodes, links, "MULTIPLY", lag, 0.5),
        ),
        0.80,
        label="swayPhase",
    )
    sway = _math(nodes, links, "SINE", sway_phase, label="sway")

    # breeze envelope
    breeze = _math(
        nodes,
        links,
        "ADD",
        0.90,
        _math(
            nodes,
            links,
            "MULTIPLY",
            0.10,
            _math(
                nodes, links, "SINE",
                _math(nodes, links, "ADD", clock_phase, 0.35),
            ),
        ),
        label="breeze",
    )

    # motion
    motion_numerator = _math(
        nodes,
        links,
        "MULTIPLY",
        breeze,
        _math(
            nodes,
            links,
            "ADD",
            _math(nodes, links, "ADD", primary,
                  _math(nodes, links, "MULTIPLY", follow_weight, follow)),
            _math(nodes, links, "MULTIPLY", slow_sway, sway),
        ),
        label="motionNumerator",
    )
    motion = _math(
        nodes,
        links,
        "DIVIDE",
        motion_numerator,
        _math(
            nodes,
            links,
            "ADD",
            _math(nodes, links, "ADD", 1.0, follow_weight),
            slow_sway,
        ),
        label="motion",
    )

    # curl
    curl = _math(
        nodes,
        links,
        "DIVIDE",
        _math(
            nodes,
            links,
            "MULTIPLY",
            breeze,
            _math(
                nodes,
                links,
                "ADD",
                cos_phase,
                _math(nodes, links, "MULTIPLY", follow_weight, cos_tip),
            ),
        ),
        _math(nodes, links, "ADD", 1.0, follow_weight),
        label="curl",
    )
    curl_strength = _math(
        nodes, links, "MULTIPLY", curl_amount, along_mane, label="curlStrength"
    )
    amplitude_limit = _math(
        nodes,
        links,
        "DIVIDE",
        1.0,
        _math(
            nodes,
            links,
            "SQRT",
            _math(
                nodes,
                links,
                "ADD",
                1.0,
                _math(nodes, links, "MULTIPLY", curl_strength, curl_strength),
            ),
        ),
        label="amplitudeLimit",
    )
    displacement_scale = _math(
        nodes,
        links,
        "MULTIPLY",
        amplitude,
        _math(nodes, links, "MULTIPLY", envelope, amplitude_limit),
        label="displacementScale",
    )

    # forward and curl directions in Blender local space
    forward = _combine(nodes, links, -1.0, 0.0, 0.0)
    curl_direction = _combine(nodes, links, 0.0, 0.0, -1.0)

    forward_displacement = _vector_math(
        nodes, links, "SCALE", forward, motion, label="forwardDisplacement"
    )
    curl_displacement = _vector_math(
        nodes,
        links,
        "SCALE",
        curl_direction,
        _math(nodes, links, "MULTIPLY", curl, curl_strength),
        label="curlDisplacement",
    )
    displacement = _vector_math(
        nodes,
        links,
        "SCALE",
        _vector_math(
            nodes, links, "ADD", forward_displacement, curl_displacement
        ),
        displacement_scale,
        label="displacement",
    )

    set_position = nodes.new("GeometryNodeSetPosition")
    set_position.location = (1000, 0)
    links.new(group_input.outputs["Geometry"], set_position.inputs["Geometry"])
    links.new(displacement, set_position.inputs["Offset"])
    links.new(set_position.outputs[0], group_output.inputs[0])

    return node_group


def get_mane_wave_group() -> bpy.types.GeometryNodeTree:
    node_group = bpy.data.node_groups.get(MANE_WAVE_GROUP_NAME)
    if (
        node_group is not None
        and node_group.get("rk_mane_wave_version") == MANE_WAVE_VERSION
    ):
        return node_group

    # If an older/incompatible group exists, keep it around for existing users
    # and create a fresh one with a numeric suffix.
    return _build_mane_wave_group()


def bake_mane_along(
    obj: bpy.types.Object,
    rk_model,
):
    """Store the shader's ``alongMane`` value as a mesh point attribute."""
    mesh = obj.data
    attribute = mesh.attributes.get(MANE_ALONG_ATTRIBUTE)
    if attribute is None:
        attribute = mesh.attributes.new(
            name=MANE_ALONG_ATTRIBUTE,
            type="FLOAT",
            domain="POINT",
        )

    for vertex in mesh.vertices:
        if vertex.index >= len(rk_model.verts):
            continue

        root_weight = sum(
            bone.weight
            for bone in rk_model.verts[vertex.index].bones
            if bone.bone in ROOT_BONE_INDICES
        )
        along_mane = min(max((1.0 - root_weight) * (4.0 / 3.0), 0.0), 1.0)
        attribute.data[vertex.index].value = along_mane


def add_mane_wave_modifier(
    obj: bpy.types.Object,
    material: bpy.types.Material,
):
    """Add the mane deformation modifier before the Armature modifier."""
    node_group = get_mane_wave_group()

    modifier = obj.modifiers.new(MANE_WAVE_MODIFIER_NAME, "NODES")
    modifier.node_group = node_group

    set_modifier_input(modifier, "Amplitude", MANE_AMPLITUDE)
    set_modifier_input(modifier, "Wave Speed", MANE_SPEED)
    set_modifier_input(modifier, "Wavelength", MANE_WAVELENGTH)
    set_modifier_input(modifier, "Tip Wave Scale", MANE_TIP_WAVE_SCALE)
    set_modifier_input(modifier, "Follow Through", MANE_FOLLOW_THROUGH)
    set_modifier_input(modifier, "Slow Sway", MANE_SLOW_SWAY)
    set_modifier_input(modifier, "Curl Amount", MANE_CURL_AMOUNT)

    add_hair_time_driver(modifier, material)

    # The shader deforms the rest pose before skinning, so this must run
    # before the Armature modifier.
    index = obj.modifiers.find(modifier.name)
    obj.modifiers.move(index, 0)

    return modifier
