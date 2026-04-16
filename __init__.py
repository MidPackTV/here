# MotoTrack Tools — Motocross track creator for Blender 5.1
# Draw a curve over terrain, assign both to the tool, and it carves a believable
# rideable track with width, depth, banking, berms, jumps and surface detail.
#
# Install: Edit > Preferences > Add-ons > Install... point to this folder's zip,
# or just copy this folder into your Blender scripts/addons/.
#
# Author: built for Logan (MotoScape / Fluffy's Garage workflow)

bl_info = {
    "name": "MotoTrack Tools",
    "author": "MotoScape",
    "version": (0, 1, 0),
    "blender": (5, 1, 0),
    "location": "View3D > Sidebar > MotoTrack",
    "description": "Carve motocross tracks into terrain using a centerline curve",
    "category": "3D View",
}

import bpy
import math
from bpy.types import Operator, Panel, PropertyGroup
from bpy.props import (
    FloatProperty, IntProperty, BoolProperty, StringProperty,
    PointerProperty, EnumProperty, FloatVectorProperty, CollectionProperty,
)
from mathutils import Vector

# =============================================================================
# Node tree construction helpers
# =============================================================================

def _is_socket(x):
    return isinstance(x, bpy.types.NodeSocket)

class NG:
    """Compact wrapper around a GeometryNodeTree to cut noise when wiring nodes."""
    def __init__(self, name, fresh=True):
        if fresh and name in bpy.data.node_groups:
            bpy.data.node_groups.remove(bpy.data.node_groups[name])
        if name in bpy.data.node_groups:
            self.t = bpy.data.node_groups[name]
        else:
            self.t = bpy.data.node_groups.new(name, "GeometryNodeTree")
        self.name = name
        self._y = 0

    # ---- interface ----
    def inp(self, name, typ="NodeSocketFloat", default=None, mn=None, mx=None, sub=None, desc=""):
        s = self.t.interface.new_socket(name, in_out='INPUT', socket_type=typ)
        if desc: s.description = desc
        if default is not None:
            try: s.default_value = default
            except: pass
        if mn is not None:
            try: s.min_value = mn
            except: pass
        if mx is not None:
            try: s.max_value = mx
            except: pass
        if sub is not None:
            try: s.subtype = sub
            except: pass
        return s

    def out(self, name, typ="NodeSocketFloat"):
        return self.t.interface.new_socket(name, in_out='OUTPUT', socket_type=typ)

    # ---- node factory ----
    def n(self, bl_idname, loc=None, **kw):
        node = self.t.nodes.new(bl_idname)
        if loc is not None:
            node.location = loc
        for k, v in kw.items():
            setattr(node, k, v)
        return node

    def link(self, a, b):
        return self.t.links.new(a, b)

    # ---- frame labels (for visual grouping in the node editor) ----
    def frame(self, label, color=None):
        """Create a Frame (NodeFrame) used to visually group nodes.

        Pass the returned frame as `parent=` when creating child nodes
        (or call `.parent = frame` later) to place them inside.
        """
        f = self.t.nodes.new("NodeFrame")
        f.label = label
        f.use_custom_color = bool(color)
        if color:
            f.color = color
        return f

    def assign_frame(self, frame, *nodes):
        """Reparent one or more nodes into a frame."""
        for node in nodes:
            try:
                node.parent = frame
            except Exception:
                pass

    # ---- math helpers ----
    def math(self, op, a=None, b=None, c=None, loc=(0, 0), clamp=False):
        m = self.n("ShaderNodeMath", loc=loc, operation=op)
        m.use_clamp = clamp
        for i, v in enumerate((a, b, c)):
            if v is None: continue
            if _is_socket(v): self.link(v, m.inputs[i])
            else: m.inputs[i].default_value = v
        return m.outputs[0]

    def vmath(self, op, a=None, b=None, c=None, loc=(0, 0)):
        m = self.n("ShaderNodeVectorMath", loc=loc, operation=op)
        for i, v in enumerate((a, b, c)):
            if v is None: continue
            if _is_socket(v): self.link(v, m.inputs[i])
            else:
                try: m.inputs[i].default_value = v
                except: pass
        # Some ops expose a scalar output at index 1
        return m.outputs[0]

    def combxyz(self, x=0.0, y=0.0, z=0.0, loc=(0, 0)):
        c = self.n("ShaderNodeCombineXYZ", loc=loc)
        for i, v in enumerate((x, y, z)):
            if _is_socket(v): self.link(v, c.inputs[i])
            else: c.inputs[i].default_value = v
        return c.outputs[0]

    def sepxyz(self, v, loc=(0, 0)):
        s = self.n("ShaderNodeSeparateXYZ", loc=loc)
        if _is_socket(v): self.link(v, s.inputs[0])
        return s.outputs[0], s.outputs[1], s.outputs[2]

    def mix(self, a, b, fac, data_type='FLOAT', loc=(0, 0)):
        m = self.n("ShaderNodeMix", loc=loc, data_type=data_type)
        m.inputs[0].default_value = 0.5
        if _is_socket(fac): self.link(fac, m.inputs[0])
        else: m.inputs[0].default_value = fac
        ai, bi, oi = (2, 3, 0) if data_type == 'FLOAT' else (4, 5, 1) if data_type == 'VECTOR' else (6, 7, 2)
        if _is_socket(a): self.link(a, m.inputs[ai])
        else: m.inputs[ai].default_value = a
        if _is_socket(b): self.link(b, m.inputs[bi])
        else: m.inputs[bi].default_value = b
        return m.outputs[oi]

    def mapr(self, v, fmin, fmax, tmin, tmax, clamp=True, loc=(0, 0), interp='LINEAR'):
        m = self.n("ShaderNodeMapRange", loc=loc)
        m.clamp = clamp
        m.interpolation_type = interp
        # inputs: Value, FromMin, FromMax, ToMin, ToMax
        inp_socket = m.inputs[0]
        if _is_socket(v): self.link(v, inp_socket)
        else: inp_socket.default_value = v
        for i, val in enumerate((fmin, fmax, tmin, tmax), start=1):
            if _is_socket(val): self.link(val, m.inputs[i])
            else: m.inputs[i].default_value = val
        return m.outputs[0]

    def clampn(self, v, mn, mx, loc=(0, 0)):
        c = self.n("ShaderNodeClamp", loc=loc)
        if _is_socket(v): self.link(v, c.inputs[0])
        else: c.inputs[0].default_value = v
        if _is_socket(mn): self.link(mn, c.inputs[1])
        else: c.inputs[1].default_value = mn
        if _is_socket(mx): self.link(mx, c.inputs[2])
        else: c.inputs[2].default_value = mx
        return c.outputs[0]

    def group_input(self, loc=(-2000, 0)):
        gi = self.n("NodeGroupInput", loc=loc)
        return gi

    def group_output(self, loc=(2000, 0)):
        return self.n("NodeGroupOutput", loc=loc)

    def call_group(self, group_name, loc=(0, 0)):
        """Drop an instance of a named sub-group."""
        g = self.n("GeometryNodeGroup", loc=loc)
        g.node_tree = bpy.data.node_groups[group_name]
        return g


# =============================================================================
# Node group builders — each layer
# =============================================================================

NG_PROJECT = "MT_ProjectCurveOnTerrain"
NG_DIST    = "MT_DistanceField"
NG_CARVE   = "MT_CarveBanking"
NG_BERMS   = "MT_Berms"
NG_JUMPS   = "MT_Jumps"
NG_SURF    = "MT_SurfaceDetail"
NG_MASTER  = "MT_MotocrossTrack"


def build_project_group():
    """Resample the input curve, raycast each sample down onto the terrain, and
    return a Points geometry version of the projected curve that carries named
    attributes: mt_tangent (horizontal tangent), mt_u (0..1 along curve), mt_cz
    (projected Z)."""
    g = NG(NG_PROJECT)
    # IO
    g.inp("Terrain", "NodeSocketGeometry", desc="Incoming terrain mesh")
    g.inp("Curve",   "NodeSocketGeometry", desc="Center spline geometry")
    g.inp("Samples", "NodeSocketInt", default=512, mn=8, mx=8192)
    g.inp("Ray Distance", "NodeSocketFloat", default=1000.0, mn=0.1, sub='DISTANCE')
    g.inp("Height Offset", "NodeSocketFloat", default=0.02, sub='DISTANCE')
    g.inp("Smoothing", "NodeSocketInt", default=2, mn=0, mx=10)

    g.out("Projected Curve", "NodeSocketGeometry")
    g.out("Projected Points", "NodeSocketGeometry")
    g.out("Point Count", "NodeSocketInt")

    gi = g.group_input(loc=(-1800, 0))
    go = g.group_output(loc=(2600, 0))

    # --- 1. Resample curve to fixed count (Mode is a menu socket in 5.1) ---
    resample = g.n("GeometryNodeResampleCurve", loc=(-1500, 100))
    try:
        resample.inputs["Mode"].default_value = 'COUNT'
    except Exception:
        try: resample.inputs["Mode"].default_value = 'Count'
        except Exception: pass
    g.link(gi.outputs["Curve"], resample.inputs["Curve"])
    g.link(gi.outputs["Samples"], resample.inputs["Count"])

    # --- 2. Build ray source = (original XY, original Z + Ray Distance) for each point ---
    # Raycast in geometry nodes evaluates per-domain of the geometry it flows into,
    # so when we drive SetPosition with raycast output, it runs per-curve-point.
    orig_pos = g.n("GeometryNodeInputPosition", loc=(-1200, 200))
    lift_vec = g.combxyz(x=0.0, y=0.0, z=gi.outputs["Ray Distance"], loc=(-1200, 50))
    src_pos = g.vmath("ADD", a=orig_pos.outputs[0], b=lift_vec, loc=(-1000, 150))

    # --- 3. Raycast down onto terrain ---
    raycast = g.n("GeometryNodeRaycast", loc=(-700, 300))
    # In Blender 5.1 the old `mapping` python property was moved to the
    # "Interpolation" input socket (menu). We don't use the Attribute input,
    # so the interpolation mode is irrelevant — just leave it at default.
    try:
        raycast.data_type = 'FLOAT_VECTOR'
    except Exception:
        pass
    g.link(gi.outputs["Terrain"], raycast.inputs["Target Geometry"])
    g.link(src_pos, raycast.inputs["Source Position"])
    dir_v = g.combxyz(x=0.0, y=0.0, z=-1.0, loc=(-1000, 400))
    g.link(dir_v, raycast.inputs["Ray Direction"])
    max_len = g.math("MULTIPLY", a=gi.outputs["Ray Distance"], b=2.0, loc=(-1000, 300))
    g.link(max_len, raycast.inputs["Ray Length"])

    # --- 4. Final projected position = hit + (0,0,height_offset) if hit, else original ---
    ho_vec = g.combxyz(x=0.0, y=0.0, z=gi.outputs["Height Offset"], loc=(-400, 200))
    hit_plus = g.vmath("ADD", a=raycast.outputs["Hit Position"], b=ho_vec, loc=(-200, 300))
    # Bool → float for mix fac (Is Hit socket is already a boolean; mix takes float 0..1)
    is_hit_f = g.math("MULTIPLY", a=raycast.outputs["Is Hit"], b=1.0, loc=(-200, 120))
    chosen_pos = g.mix(orig_pos.outputs[0], hit_plus, is_hit_f, data_type='VECTOR', loc=(0, 250))

    # --- 5. Apply onto a copy of the resampled curve ---
    set_pos = g.n("GeometryNodeSetPosition", loc=(250, 150))
    g.link(resample.outputs["Curve"], set_pos.inputs["Geometry"])
    g.link(chosen_pos, set_pos.inputs["Position"])
    proj_curve = set_pos.outputs["Geometry"]

    # --- 6. Build a points mesh from the projected curve, grabbing its tangent field ---
    c2p = g.n("GeometryNodeCurveToPoints", loc=(500, 150))
    c2p.mode = 'EVALUATED'
    g.link(proj_curve, c2p.inputs["Curve"])
    pts_geo = c2p.outputs["Points"]
    pts_tan = c2p.outputs["Tangent"]

    # --- 7. Store mt_tangent on the points ---
    store_tan = g.n("GeometryNodeStoreNamedAttribute", loc=(800, 150))
    store_tan.data_type = 'FLOAT_VECTOR'
    store_tan.domain = 'POINT'
    store_tan.inputs["Name"].default_value = "mt_tangent"
    g.link(pts_geo, store_tan.inputs["Geometry"])
    g.link(pts_tan, store_tan.inputs["Value"])

    # --- 8. Store mt_u = index / (samples - 1) ---
    idx = g.n("GeometryNodeInputIndex", loc=(800, -40))
    cm1 = g.math("SUBTRACT", a=gi.outputs["Samples"], b=1.0, loc=(1000, -40))
    u_val = g.math("DIVIDE", a=idx.outputs[0], b=cm1, loc=(1150, -40))
    store_u = g.n("GeometryNodeStoreNamedAttribute", loc=(1350, 150))
    store_u.data_type = 'FLOAT'
    store_u.domain = 'POINT'
    store_u.inputs["Name"].default_value = "mt_u"
    g.link(store_tan.outputs[0], store_u.inputs["Geometry"])
    g.link(u_val, store_u.inputs["Value"])

    # --- 9. Store mt_cz = position.z of each projected point ---
    pos2 = g.n("GeometryNodeInputPosition", loc=(1350, -80))
    _, _, cz = g.sepxyz(pos2.outputs[0], loc=(1500, -80))
    store_cz = g.n("GeometryNodeStoreNamedAttribute", loc=(1700, 150))
    store_cz.data_type = 'FLOAT'
    store_cz.domain = 'POINT'
    store_cz.inputs["Name"].default_value = "mt_cz"
    g.link(store_u.outputs[0], store_cz.inputs["Geometry"])
    g.link(cz, store_cz.inputs["Value"])

    # --- Outputs ---
    g.link(proj_curve, go.inputs["Projected Curve"])
    g.link(store_cz.outputs[0], go.inputs["Projected Points"])
    g.link(gi.outputs["Samples"], go.inputs["Point Count"])

    return g.t


def build_distance_field_group():
    """For every point in incoming geometry, sample nearest projected-curve point;
    output signed perpendicular distance (+left / -right), center Z, tangent, and u.
    Captured as Named Attributes on the geometry so downstream groups can read them."""
    g = NG(NG_DIST)
    g.inp("Geometry", "NodeSocketGeometry")
    g.inp("Projected Points", "NodeSocketGeometry")
    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-1400, 0))
    go = g.group_output(loc=(1600, 0))

    # Nearest sample on projected points
    sn = g.n("GeometryNodeSampleNearest", loc=(-1000, 200))
    sn.domain = 'POINT'
    g.link(gi.outputs["Projected Points"], sn.inputs["Geometry"])
    pos = g.n("GeometryNodeInputPosition", loc=(-1200, 100))
    g.link(pos.outputs[0], sn.inputs["Sample Position"])

    # Sample Position attribute at that index
    si_pos = g.n("GeometryNodeSampleIndex", loc=(-720, 400))
    si_pos.data_type = 'FLOAT_VECTOR'
    si_pos.domain = 'POINT'
    g.link(gi.outputs["Projected Points"], si_pos.inputs["Geometry"])
    pos_attr = g.n("GeometryNodeInputPosition", loc=(-950, 450))
    g.link(pos_attr.outputs[0], si_pos.inputs["Value"])
    g.link(sn.outputs["Index"], si_pos.inputs["Index"])

    # Sample Tangent attribute (mt_tangent)
    na_tan = g.n("GeometryNodeInputNamedAttribute", loc=(-950, 200))
    na_tan.data_type = 'FLOAT_VECTOR'
    na_tan.inputs[0].default_value = "mt_tangent"
    si_tan = g.n("GeometryNodeSampleIndex", loc=(-720, 200))
    si_tan.data_type = 'FLOAT_VECTOR'
    si_tan.domain = 'POINT'
    g.link(gi.outputs["Projected Points"], si_tan.inputs["Geometry"])
    g.link(na_tan.outputs[0], si_tan.inputs["Value"])
    g.link(sn.outputs["Index"], si_tan.inputs["Index"])

    # Sample u
    na_u = g.n("GeometryNodeInputNamedAttribute", loc=(-950, 0))
    na_u.data_type = 'FLOAT'
    na_u.inputs[0].default_value = "mt_u"
    si_u = g.n("GeometryNodeSampleIndex", loc=(-720, 0))
    si_u.data_type = 'FLOAT'
    si_u.domain = 'POINT'
    g.link(gi.outputs["Projected Points"], si_u.inputs["Geometry"])
    g.link(na_u.outputs[0], si_u.inputs["Value"])
    g.link(sn.outputs["Index"], si_u.inputs["Index"])

    # Sample center Z
    na_cz = g.n("GeometryNodeInputNamedAttribute", loc=(-950, -200))
    na_cz.data_type = 'FLOAT'
    na_cz.inputs[0].default_value = "mt_cz"
    si_cz = g.n("GeometryNodeSampleIndex", loc=(-720, -200))
    si_cz.data_type = 'FLOAT'
    si_cz.domain = 'POINT'
    g.link(gi.outputs["Projected Points"], si_cz.inputs["Geometry"])
    g.link(na_cz.outputs[0], si_cz.inputs["Value"])
    g.link(sn.outputs["Index"], si_cz.inputs["Index"])

    # Horizontal vector from curve point to terrain vertex (xy only)
    # offset = (vertex.xy, 0) - (curve.xy, 0)
    vx, vy, _ = g.sepxyz(pos.outputs[0], loc=(-500, 100))
    cx, cy, _ = g.sepxyz(si_pos.outputs[0], loc=(-500, 400))
    ox = g.math("SUBTRACT", a=vx, b=cx, loc=(-300, 300))
    oy = g.math("SUBTRACT", a=vy, b=cy, loc=(-300, 200))
    off = g.combxyz(x=ox, y=oy, z=0.0, loc=(-120, 250))

    # Horizontal tangent (flatten z)
    tx, ty, _ = g.sepxyz(si_tan.outputs[0], loc=(-500, 0))
    tan_h = g.combxyz(x=tx, y=ty, z=0.0, loc=(-300, 0))
    # Normalize horizontal tangent
    tan_n = g.vmath("NORMALIZE", a=tan_h, loc=(-120, 0))

    # distance = length(offset)
    dist = g.vmath("LENGTH", a=off, loc=(100, 350))
    # But vector_math LENGTH outputs at .outputs[1] (Value) in Blender
    # Fix: set dist to the correct output
    vmath_len = g.t.nodes[-1]  # last created = the LENGTH node
    # Rebuild properly to grab Value output (index 1)
    len_n = g.n("ShaderNodeVectorMath", loc=(100, 350), operation='LENGTH')
    g.link(off, len_n.inputs[0])
    dist = len_n.outputs[1]  # Value
    # Clean the earlier vmath LENGTH duplicate
    g.t.nodes.remove(vmath_len)

    # Signed distance: cross(offset, tangent).z
    cross = g.vmath("CROSS_PRODUCT", a=tan_n, b=off, loc=(100, 150))
    _, _, cz_sign = g.sepxyz(cross, loc=(280, 150))
    # sign = sign of cz_sign
    sgn = g.math("SIGN", a=cz_sign, loc=(440, 150))
    # signed_dist = dist * sign
    sd = g.math("MULTIPLY", a=dist, b=sgn, loc=(620, 250))

    # Store everything as named attributes
    sto_sd = g.n("GeometryNodeStoreNamedAttribute", loc=(820, 300))
    sto_sd.data_type = 'FLOAT'; sto_sd.domain = 'POINT'
    sto_sd.inputs["Name"].default_value = "mt_signed_dist"
    g.link(gi.outputs["Geometry"], sto_sd.inputs["Geometry"])
    g.link(sd, sto_sd.inputs["Value"])

    sto_d = g.n("GeometryNodeStoreNamedAttribute", loc=(1000, 300))
    sto_d.data_type = 'FLOAT'; sto_d.domain = 'POINT'
    sto_d.inputs["Name"].default_value = "mt_abs_dist"
    g.link(sto_sd.outputs[0], sto_d.inputs["Geometry"])
    g.link(dist, sto_d.inputs["Value"])

    sto_u = g.n("GeometryNodeStoreNamedAttribute", loc=(1180, 300))
    sto_u.data_type = 'FLOAT'; sto_u.domain = 'POINT'
    sto_u.inputs["Name"].default_value = "mt_u_at_vert"
    g.link(sto_d.outputs[0], sto_u.inputs["Geometry"])
    g.link(si_u.outputs[0], sto_u.inputs["Value"])

    sto_cz = g.n("GeometryNodeStoreNamedAttribute", loc=(1360, 300))
    sto_cz.data_type = 'FLOAT'; sto_cz.domain = 'POINT'
    sto_cz.inputs["Name"].default_value = "mt_center_z"
    g.link(sto_u.outputs[0], sto_cz.inputs["Geometry"])
    g.link(si_cz.outputs[0], sto_cz.inputs["Value"])

    sto_t = g.n("GeometryNodeStoreNamedAttribute", loc=(1540, 300))
    sto_t.data_type = 'FLOAT_VECTOR'; sto_t.domain = 'POINT'
    sto_t.inputs["Name"].default_value = "mt_nearest_tan"
    g.link(sto_cz.outputs[0], sto_t.inputs["Geometry"])
    g.link(tan_n, sto_t.inputs["Value"])

    g.link(sto_t.outputs[0], go.inputs["Geometry"])
    return g.t


def _sample_float_attr(g, name, loc=(0, 0)):
    """Utility: read a float named attribute on the current geometry."""
    n = g.n("GeometryNodeInputNamedAttribute", loc=loc)
    n.data_type = 'FLOAT'
    n.inputs[0].default_value = name
    return n.outputs[0]


def _sample_vec_attr(g, name, loc=(0, 0)):
    n = g.n("GeometryNodeInputNamedAttribute", loc=loc)
    n.data_type = 'FLOAT_VECTOR'
    n.inputs[0].default_value = name
    return n.outputs[0]


def build_carve_group():
    """Carve profile + flatten + banking applied to terrain Z."""
    g = NG(NG_CARVE)
    g.inp("Geometry", "NodeSocketGeometry")
    g.inp("Track Width", "NodeSocketFloat", default=3.0, mn=0.1, mx=50.0, sub='DISTANCE')
    g.inp("Blend Width", "NodeSocketFloat", default=2.5, mn=0.0, mx=50.0, sub='DISTANCE')
    g.inp("Carve Depth", "NodeSocketFloat", default=0.3, mn=0.0, mx=20.0, sub='DISTANCE')
    g.inp("Falloff Sharpness", "NodeSocketFloat", default=2.0, mn=0.1, mx=8.0)
    g.inp("Flatten Strength", "NodeSocketFloat", default=1.0, mn=0.0, mx=1.0)
    g.inp("Banking Amount", "NodeSocketFloat", default=0.0, mn=-2.0, mx=2.0)
    g.inp("Banking Falloff", "NodeSocketFloat", default=1.0, mn=0.1, mx=8.0)
    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-1800, 0))
    go = g.group_output(loc=(2000, 0))

    # Read captured attributes
    sd = _sample_float_attr(g, "mt_signed_dist", loc=(-1500, 400))
    ad = _sample_float_attr(g, "mt_abs_dist", loc=(-1500, 200))
    cz = _sample_float_attr(g, "mt_center_z", loc=(-1500, 0))

    # Normalized cross-section coord u = ad / width, clamped 0..1
    u = g.math("DIVIDE", a=ad, b=gi.outputs["Track Width"], loc=(-1250, 300))
    u_c = g.clampn(u, 0.0, 1.0, loc=(-1050, 300))

    # Carve profile: -depth * (1 - u^sharpness)
    u_p = g.math("POWER", a=u_c, b=gi.outputs["Falloff Sharpness"], loc=(-850, 300))
    one_minus = g.math("SUBTRACT", a=1.0, b=u_p, loc=(-650, 300))
    carve_mag = g.math("MULTIPLY", a=one_minus, b=gi.outputs["Carve Depth"], loc=(-450, 300))
    carve_z = g.math("MULTIPLY", a=carve_mag, b=-1.0, loc=(-250, 300))  # negative = carve down

    # target_z = center_z + carve_z
    target_z = g.math("ADD", a=cz, b=carve_z, loc=(-50, 300))

    # Mask: smoothly fade from 1 inside width to 0 outside width+blend
    # fac = 1 - smoothstep(ad, width, width + blend)
    w_plus_b = g.math("ADD", a=gi.outputs["Track Width"], b=gi.outputs["Blend Width"], loc=(-1250, 100))
    mask_raw = g.mapr(ad, gi.outputs["Track Width"], w_plus_b, 1.0, 0.0, clamp=True, loc=(-1050, 100), interp='SMOOTHSTEP')
    # When ad < width, mask should still be 1 — map_range clamped at 1 handles that.

    # Influence factor = mask * Flatten Strength
    infl = g.math("MULTIPLY", a=mask_raw, b=gi.outputs["Flatten Strength"], loc=(-850, 100))

    # Banking: tilt = banking_amount * signed_dist, scaled by banking falloff (inside the width only)
    bank_u = g.math("DIVIDE", a=sd, b=gi.outputs["Track Width"], loc=(-1050, -100))
    bank_u_c = g.clampn(bank_u, -1.0, 1.0, loc=(-850, -100))
    # Apply banking falloff as |u|^falloff * sign(u)
    bank_abs = g.math("ABSOLUTE", a=bank_u_c, loc=(-650, -100))
    bank_pow = g.math("POWER", a=bank_abs, b=gi.outputs["Banking Falloff"], loc=(-450, -100))
    bank_sign = g.math("SIGN", a=bank_u_c, loc=(-450, -250))
    bank_shape = g.math("MULTIPLY", a=bank_pow, b=bank_sign, loc=(-250, -150))
    # Scale by banking amount * width (so amount 1 = full width at edge — reasonable units)
    bank_magw = g.math("MULTIPLY", a=bank_shape, b=gi.outputs["Track Width"], loc=(-50, -150))
    bank_z = g.math("MULTIPLY", a=bank_magw, b=gi.outputs["Banking Amount"], loc=(150, -150))

    # Final new Z = mix(current_z, target_z + bank_z, infl)
    target_plus_bank = g.math("ADD", a=target_z, b=bank_z, loc=(350, 100))

    # We need the current Z of the vertex to mix with
    pos = g.n("GeometryNodeInputPosition", loc=(350, -350))
    px, py, pz = g.sepxyz(pos.outputs[0], loc=(550, -350))
    mixed_z = g.mix(pz, target_plus_bank, infl, data_type='FLOAT', loc=(750, 0))

    # Reassemble position
    newpos = g.combxyz(x=px, y=py, z=mixed_z, loc=(950, -100))

    # Apply
    sp = g.n("GeometryNodeSetPosition", loc=(1200, 0))
    g.link(gi.outputs["Geometry"], sp.inputs["Geometry"])
    g.link(newpos, sp.inputs["Position"])

    # Also store the track mask as an attribute for downstream groups
    sto_m = g.n("GeometryNodeStoreNamedAttribute", loc=(1500, 0))
    sto_m.data_type = 'FLOAT'; sto_m.domain = 'POINT'
    sto_m.inputs["Name"].default_value = "mt_track_mask"
    g.link(sp.outputs["Geometry"], sto_m.inputs["Geometry"])
    g.link(mask_raw, sto_m.inputs["Value"])

    g.link(sto_m.outputs[0], go.inputs["Geometry"])
    return g.t


def build_berms_group():
    """Add outside-corner berm buildup, gated by distance to nearest marker in a collection."""
    g = NG(NG_BERMS)
    g.inp("Geometry", "NodeSocketGeometry")
    g.inp("Berm Markers", "NodeSocketCollection")
    g.inp("Berm Height", "NodeSocketFloat", default=0.5, mn=0.0, mx=10.0, sub='DISTANCE')
    g.inp("Berm Falloff", "NodeSocketFloat", default=4.0, mn=0.1, mx=50.0, sub='DISTANCE')
    g.inp("Berm Threshold", "NodeSocketFloat", default=0.3, mn=0.0, mx=1.0)
    g.inp("Berm Sharpness", "NodeSocketFloat", default=2.0, mn=0.5, mx=8.0)
    g.inp("Berm Lip", "NodeSocketFloat", default=0.15, mn=0.0, mx=1.0)
    g.inp("Berm Side", "NodeSocketFloat", default=1.0, mn=-1.0, mx=1.0)
    g.inp("Track Width", "NodeSocketFloat", default=3.0, sub='DISTANCE')
    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-2000, 0))
    go = g.group_output(loc=(2000, 0))

    # Get marker collection as instances, then materialize one point per instance
    col = g.n("GeometryNodeCollectionInfo", loc=(-1700, 200))
    col.transform_space = 'ORIGINAL'
    col.inputs["Separate Children"].default_value = True
    col.inputs["Reset Children"].default_value = False
    g.link(gi.outputs["Berm Markers"], col.inputs["Collection"])
    # InstancesToPoints gives one point per instance at its origin — works even if
    # the instances are empty objects with no mesh.
    i2p = g.n("GeometryNodeInstancesToPoints", loc=(-1450, 200))
    g.link(col.outputs["Instances"], i2p.inputs["Instances"])
    points = i2p.outputs["Points"]

    # Sample nearest marker point
    sn = g.n("GeometryNodeSampleNearest", loc=(-1150, 200))
    sn.domain = 'POINT'
    g.link(points, sn.inputs["Geometry"])
    pos = g.n("GeometryNodeInputPosition", loc=(-1350, 50))
    g.link(pos.outputs[0], sn.inputs["Sample Position"])

    # Nearest marker position
    si = g.n("GeometryNodeSampleIndex", loc=(-900, 200))
    si.data_type = 'FLOAT_VECTOR'; si.domain = 'POINT'
    g.link(points, si.inputs["Geometry"])
    mk_pos = g.n("GeometryNodeInputPosition", loc=(-1100, 380))
    g.link(mk_pos.outputs[0], si.inputs["Value"])
    g.link(sn.outputs["Index"], si.inputs["Index"])

    # Horizontal distance to nearest marker
    vx, vy, _ = g.sepxyz(pos.outputs[0], loc=(-700, 300))
    mx, my, _ = g.sepxyz(si.outputs[0], loc=(-700, 150))
    dx = g.math("SUBTRACT", a=vx, b=mx, loc=(-520, 250))
    dy = g.math("SUBTRACT", a=vy, b=my, loc=(-520, 150))
    dx2 = g.math("MULTIPLY", a=dx, b=dx, loc=(-340, 250))
    dy2 = g.math("MULTIPLY", a=dy, b=dy, loc=(-340, 150))
    sum2 = g.math("ADD", a=dx2, b=dy2, loc=(-180, 200))
    dist_m = g.math("SQRT", a=sum2, loc=(-20, 200))

    # Marker influence: 1 near 0, 0 at falloff
    infl_m = g.mapr(dist_m, 0.0, gi.outputs["Berm Falloff"], 1.0, 0.0, clamp=True, loc=(180, 200), interp='SMOOTHSTEP')

    # Cross-section berm profile: berm only on chosen side of curve
    sd = _sample_float_attr(g, "mt_signed_dist", loc=(-200, -100))
    # normalized signed x = sd / width
    nx = g.math("DIVIDE", a=sd, b=gi.outputs["Track Width"], loc=(0, -100))
    # Multiply by desired side — if Berm Side = +1, positive sd is the "berm side"; -1 flips it.
    nx_side = g.math("MULTIPLY", a=nx, b=gi.outputs["Berm Side"], loc=(180, -100))
    # (nx_side - threshold) / (1 - threshold)
    ratio_top = g.math("SUBTRACT", a=nx_side, b=gi.outputs["Berm Threshold"], loc=(360, -100))
    ratio_bot = g.math("SUBTRACT", a=1.0, b=gi.outputs["Berm Threshold"], loc=(360, -220))
    ratio = g.math("DIVIDE", a=ratio_top, b=ratio_bot, loc=(540, -150))
    # max(0, ratio) ^ sharpness
    ratio_m = g.math("MAXIMUM", a=ratio, b=0.0, loc=(720, -150))
    berm_shape = g.math("POWER", a=ratio_m, b=gi.outputs["Berm Sharpness"], loc=(900, -150))

    # Include a lip: when ratio > 1 - lip, add a steeper tip multiplier
    lip_edge = g.math("SUBTRACT", a=1.0, b=gi.outputs["Berm Lip"], loc=(720, -320))
    lip_fac = g.mapr(ratio, lip_edge, 1.0, 0.0, 1.0, clamp=True, loc=(900, -320))
    lip_boost = g.math("MULTIPLY", a=lip_fac, b=0.35, loc=(1080, -320))
    berm_shape2 = g.math("ADD", a=berm_shape, b=lip_boost, loc=(1260, -200))

    # Berm Z contribution = shape * berm_height * marker_influence
    berm_h = g.math("MULTIPLY", a=berm_shape2, b=gi.outputs["Berm Height"], loc=(1440, -100))
    berm_final = g.math("MULTIPLY", a=berm_h, b=infl_m, loc=(1620, -50))

    # Apply to Z (add to current position)
    pos2 = g.n("GeometryNodeInputPosition", loc=(1440, 200))
    px, py, pz = g.sepxyz(pos2.outputs[0], loc=(1620, 200))
    newz = g.math("ADD", a=pz, b=berm_final, loc=(1800, 150))
    newpos = g.combxyz(x=px, y=py, z=newz, loc=(1800, 300))

    sp = g.n("GeometryNodeSetPosition", loc=(1950, 100))
    g.link(gi.outputs["Geometry"], sp.inputs["Geometry"])
    g.link(newpos, sp.inputs["Position"])

    # Guard: if collection empty → skip. Point count on our InstancesToPoints result.
    ds = g.n("GeometryNodeAttributeDomainSize", loc=(-1100, -200))
    ds.component = 'POINTCLOUD'
    g.link(points, ds.inputs["Geometry"])
    has_pts = g.math("GREATER_THAN", a=ds.outputs["Point Count"], b=0.0, loc=(-900, -200))
    sw = g.n("GeometryNodeSwitch", loc=(2100, 100))
    sw.input_type = 'GEOMETRY'
    try:
        g.link(has_pts, sw.inputs["Switch"])
        g.link(gi.outputs["Geometry"], sw.inputs["False"])
        g.link(sp.outputs["Geometry"], sw.inputs["True"])
        g.link(sw.outputs["Output"], go.inputs["Geometry"])
    except KeyError:
        g.link(has_pts, sw.inputs[0])
        g.link(gi.outputs["Geometry"], sw.inputs[1])
        g.link(sp.outputs["Geometry"], sw.inputs[2])
        g.link(sw.outputs[0], go.inputs["Geometry"])

    return g.t


def build_jumps_group():
    """Extrude a 2D side profile across the track width to shape each jump.

    Model: at every terrain vertex we compute (s, p) — signed distance along the
    curve tangent and perpendicular to the centerline. The along-curve coord s
    drives a 2D side profile (face rise → crest plateau → landing drop). The
    perpendicular coord p drives a cross-width mask that is FLAT across the
    rideable width and only tapers to 0 in an outer shoulder zone. That keeps
    the jump level across the track. Banking and Hip are separate optional
    controls that intentionally tilt the cross-section — nothing else does.

    Per-marker transform channels (read via Instance Scale / Instance Rotation):
      scale.x              Length (m)             — along-curve span
      scale.y              Width factor           — multiplies track width
      scale.z              Height (m)             — peak height
      rotation_euler.x     Face steepness         — 0.3=mellow, 1=linear, >1=steep-at-top
      rotation_euler.y     Landing steepness      — same semantics
      rotation_euler.z     Banking tilt (radians) — cross-section tilt

    Global modifier inputs (shared by all jumps, used as fallbacks too):
      Jump Length, Jump Height, Face Steepness, Landing Steepness
      Lip Sharpness    — crest peakiness exponent on the profile
      Crest Width      — 0..1 fraction of Length that is a flat plateau on top
      Pocket Depth     — optional dip right before the face base (m)
      Hip Angle        — rotates the jump axis off the curve tangent (radians)
      Taper Amount     — 0..1, widens the shoulder taper zone for soft edges
      Width Taper      — global width-factor fallback (multiplier)
    """
    g = NG(NG_JUMPS)
    g.inp("Geometry", "NodeSocketGeometry")
    g.inp("Jump Markers", "NodeSocketCollection")
    # Fallback defaults — used when a marker's transform channel is 0
    g.inp("Jump Length", "NodeSocketFloat", default=6.0, mn=0.5, mx=60.0, sub='DISTANCE')
    g.inp("Jump Height", "NodeSocketFloat", default=1.5, mn=0.0, mx=20.0, sub='DISTANCE')
    g.inp("Face Steepness", "NodeSocketFloat", default=1.5, mn=0.3, mx=5.0)
    g.inp("Landing Steepness", "NodeSocketFloat", default=2.0, mn=0.3, mx=5.0)
    g.inp("Width Factor", "NodeSocketFloat", default=1.0, mn=0.1, mx=3.0,
          desc="Default width multiplier vs Track Width for markers whose scale.y is 0")
    g.inp("Track Width", "NodeSocketFloat", default=3.0, sub='DISTANCE')
    # True globals (shape settings shared by all jumps)
    g.inp("Lip Sharpness", "NodeSocketFloat", default=1.0, mn=0.1, mx=4.0,
          desc="Peakiness exponent on the profile — 1 = neutral, >1 = sharper crest")
    g.inp("Crest Width",   "NodeSocketFloat", default=0.15, mn=0.0, mx=0.95,
          desc="Fraction of jump length that is a FLAT plateau on top (along direction of travel)")
    g.inp("Pocket Depth",  "NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE',
          desc="Optional compression scoop just before the face")
    g.inp("Hip Angle",     "NodeSocketFloat", default=0.0, mn=-1.5, mx=1.5, sub='ANGLE',
          desc="Rotates the jump AXIS off the curve tangent — the whole profile turns together")
    g.inp("Shoulder Taper","NodeSocketFloat", default=0.2, mn=0.0, mx=1.0,
          desc="Softness of the OUTER shoulder only. 0 = 10% shoulder, 1 = 20% shoulder. "
               "Never affects the rideable width — cross-section stays FLAT inside it.")
    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-2000, 0))
    go = g.group_output(loc=(2200, 0))

    col = g.n("GeometryNodeCollectionInfo", loc=(-2000, 300))
    col.transform_space = 'ORIGINAL'
    col.inputs["Separate Children"].default_value = True
    col.inputs["Reset Children"].default_value = False
    g.link(gi.outputs["Jump Markers"], col.inputs["Collection"])

    # --- Capture each marker's transform channels into instance-domain attributes ---
    inst_scale = g.n("GeometryNodeInputInstanceScale", loc=(-2000, 100))
    inst_rot   = g.n("GeometryNodeInputInstanceRotation", loc=(-2000, -50))
    rot2euler  = g.n("FunctionNodeRotationToEuler", loc=(-1800, -50))
    g.link(inst_rot.outputs[0], rot2euler.inputs[0])

    store_size = g.n("GeometryNodeStoreNamedAttribute", loc=(-1600, 250))
    store_size.data_type = 'FLOAT_VECTOR'
    store_size.domain = 'INSTANCE'
    store_size.inputs["Name"].default_value = "jump_size"
    g.link(col.outputs["Instances"], store_size.inputs["Geometry"])
    g.link(inst_scale.outputs[0], store_size.inputs["Value"])

    store_rot = g.n("GeometryNodeStoreNamedAttribute", loc=(-1400, 250))
    store_rot.data_type = 'FLOAT_VECTOR'
    store_rot.domain = 'INSTANCE'
    store_rot.inputs["Name"].default_value = "jump_params"
    g.link(store_size.outputs[0], store_rot.inputs["Geometry"])
    g.link(rot2euler.outputs[0], store_rot.inputs["Value"])

    # Convert instances to points — carries our stored attribs onto point domain
    i2p = g.n("GeometryNodeInstancesToPoints", loc=(-1150, 250))
    g.link(store_rot.outputs[0], i2p.inputs["Instances"])
    points = i2p.outputs["Points"]

    # --- Find nearest marker for each terrain vertex ---
    sn = g.n("GeometryNodeSampleNearest", loc=(-900, 250))
    sn.domain = 'POINT'
    g.link(points, sn.inputs["Geometry"])
    pos = g.n("GeometryNodeInputPosition", loc=(-1100, 80))
    g.link(pos.outputs[0], sn.inputs["Sample Position"])

    # Nearest marker position
    si_pos = g.n("GeometryNodeSampleIndex", loc=(-700, 350))
    si_pos.data_type = 'FLOAT_VECTOR'; si_pos.domain = 'POINT'
    g.link(points, si_pos.inputs["Geometry"])
    mk_pos_src = g.n("GeometryNodeInputPosition", loc=(-900, 480))
    g.link(mk_pos_src.outputs[0], si_pos.inputs["Value"])
    g.link(sn.outputs["Index"], si_pos.inputs["Index"])

    # Nearest marker size (scale): .x=length .y=width_factor .z=height
    si_size = g.n("GeometryNodeSampleIndex", loc=(-700, 180))
    si_size.data_type = 'FLOAT_VECTOR'; si_size.domain = 'POINT'
    g.link(points, si_size.inputs["Geometry"])
    na_size = g.n("GeometryNodeInputNamedAttribute", loc=(-900, 180))
    na_size.data_type = 'FLOAT_VECTOR'
    na_size.inputs[0].default_value = "jump_size"
    g.link(na_size.outputs[0], si_size.inputs["Value"])
    g.link(sn.outputs["Index"], si_size.inputs["Index"])
    mk_length, mk_width_f, mk_height = g.sepxyz(si_size.outputs[0], loc=(-500, 180))

    # Nearest marker params (rotation euler): .x=face_steep .y=landing_steep .z=banking
    si_par = g.n("GeometryNodeSampleIndex", loc=(-700, 20))
    si_par.data_type = 'FLOAT_VECTOR'; si_par.domain = 'POINT'
    g.link(points, si_par.inputs["Geometry"])
    na_par = g.n("GeometryNodeInputNamedAttribute", loc=(-900, 20))
    na_par.data_type = 'FLOAT_VECTOR'
    na_par.inputs[0].default_value = "jump_params"
    g.link(na_par.outputs[0], si_par.inputs["Value"])
    g.link(sn.outputs["Index"], si_par.inputs["Index"])
    mk_face, mk_land, mk_bank = g.sepxyz(si_par.outputs[0], loc=(-500, 20))

    # --- Fallback logic: use per-marker values if non-zero, else global inputs ---
    def _fallback(local, global_sock, default_val, loc):
        # ok = local > 0.001 (treat 0 as "use global")
        ok = g.math("GREATER_THAN", a=local, b=0.001, loc=loc)
        if global_sock is None:
            # numeric default
            return g.mix(default_val, local, ok, data_type='FLOAT', loc=(loc[0]+180, loc[1]))
        return g.mix(global_sock, local, ok, data_type='FLOAT', loc=(loc[0]+180, loc[1]))

    length_f = _fallback(mk_length, gi.outputs["Jump Length"], 6.0, loc=(-300, 280))
    height_f = _fallback(mk_height, gi.outputs["Jump Height"], 1.5, loc=(-300, 180))
    # width factor: default 1.0 when unset
    widthf_f = _fallback(mk_width_f, None, 1.0, loc=(-300, 80))
    face_f   = _fallback(mk_face,   gi.outputs["Face Steepness"],    1.5, loc=(-300, -20))
    land_f   = _fallback(mk_land,   gi.outputs["Landing Steepness"], 2.0, loc=(-300, -120))
    bank_f   = mk_bank  # zero is valid (no banking), no fallback needed

    # --- Curve tangent at nearest terrain-vertex's nearest curve point ---
    tan  = _sample_vec_attr(g, "mt_nearest_tan", loc=(-900, -150))
    tan_n = g.vmath("NORMALIZE", a=tan, loc=(-700, -150))

    # Vertex → marker vector (XY only)
    vx, vy, _ = g.sepxyz(pos.outputs[0], loc=(0, 400))
    mx_, my_, _ = g.sepxyz(si_pos.outputs[0], loc=(0, 500))
    dx = g.math("SUBTRACT", a=vx,  b=mx_, loc=(180, 450))
    dy = g.math("SUBTRACT", a=vy,  b=my_, loc=(180, 350))
    d_vec = g.combxyz(x=dx, y=dy, z=0.0, loc=(360, 400))

    # Along-tangent coord s = dot(d_vec, tan_n)
    dot_n = g.n("ShaderNodeVectorMath", loc=(540, 400), operation='DOT_PRODUCT')
    g.link(d_vec, dot_n.inputs[0]); g.link(tan_n, dot_n.inputs[1])
    s_raw = dot_n.outputs[1]  # Value scalar output

    # Perp coord p_raw = cross(tan_n, d_vec).z (signed perpendicular distance)
    cross_n = g.n("ShaderNodeVectorMath", loc=(540, 200), operation='CROSS_PRODUCT')
    g.link(tan_n, cross_n.inputs[0]); g.link(d_vec, cross_n.inputs[1])
    _, _, p_raw = g.sepxyz(cross_n.outputs[0], loc=(720, 200))

    # --- Apply Hip Angle rotation to (s, p) ---
    # s_rot = s*cos(h) - p*sin(h)
    # p_rot = s*sin(h) + p*cos(h)
    hip_c = g.math("COSINE", a=gi.outputs["Hip Angle"], loc=(540, 60))
    hip_s = g.math("SINE",   a=gi.outputs["Hip Angle"], loc=(540, -10))
    s_cos = g.math("MULTIPLY", a=s_raw,  b=hip_c, loc=(720, 60))
    p_sin = g.math("MULTIPLY", a=p_raw,  b=hip_s, loc=(720,  0))
    s_rot = g.math("SUBTRACT", a=s_cos,  b=p_sin, loc=(900, 30))
    s_sin = g.math("MULTIPLY", a=s_raw,  b=hip_s, loc=(720, -80))
    p_cos = g.math("MULTIPLY", a=p_raw,  b=hip_c, loc=(720, -150))
    p_rot = g.math("ADD",      a=s_sin,  b=p_cos, loc=(900, -100))

    s = s_rot
    p = p_rot

    # ============================================================
    # LONGITUDINAL SIDE PROFILE  (varies with s only, flat across p)
    # ============================================================
    #   u        in [-1, +1]         — normalized along-jump coord
    #   cw       in [0, 0.5]         — half of Crest Width
    #   abs_u                        — |u|
    #   t_ramp                       — ramp coord: 1 at crest edge, 0 at base
    #                                  = (1 - max(abs_u, cw)) / (1 - cw)
    #   tf, tl                       — steepness-biased ramp coords
    #                                  = pow(t_ramp, face_steep / land_steep)
    #   face_val / land_val          — smoothstep(tf/tl): S-curve 0→1
    #   profile_val                  — mixed face or landing, plus lip-sharpness^
    # ============================================================

    half_len = g.math("MULTIPLY", a=length_f, b=0.5, loc=(1100, 250))
    u_along  = g.math("DIVIDE", a=s, b=half_len, loc=(1280, 250))
    u_clamp  = g.clampn(u_along, -1.2, 1.2, loc=(1460, 250))  # allow slight overshoot for pocket zone
    abs_u    = g.math("ABSOLUTE", a=u_clamp, loc=(1640, 250))

    # Crest half-width (clamp to 0..0.95 to prevent divide-by-zero)
    cw_half  = g.math("MULTIPLY", a=gi.outputs["Crest Width"], b=0.5, loc=(1100, 400))
    cw       = g.clampn(cw_half, 0.0, 0.48, loc=(1280, 400))

    # adjusted abs_u = max(abs_u, cw) — snaps to cw inside the crest plateau
    adj_u    = g.math("MAXIMUM", a=abs_u, b=cw, loc=(1820, 400))
    # t_raw = (1 - adj_u) / (1 - cw)
    one_m_adj = g.math("SUBTRACT", a=1.0, b=adj_u, loc=(2000, 400))
    one_m_cw  = g.math("SUBTRACT", a=1.0, b=cw,    loc=(2000, 280))
    one_m_cw_safe = g.math("MAXIMUM", a=one_m_cw, b=0.05, loc=(2180, 280))
    t_raw    = g.math("DIVIDE", a=one_m_adj, b=one_m_cw_safe, loc=(2180, 400))
    # t = clamp(t_raw, 0, 1)
    t_ramp   = g.clampn(t_raw, 0.0, 1.0, loc=(2360, 400))

    # --- face steepness bias: tf = pow(t_ramp, face_f) ---
    # Guard: ensure t_ramp >= 0 so POWER doesn't go NaN for fractional exponents
    t_face   = g.math("POWER", a=t_ramp, b=face_f, loc=(2540, 500))
    t_land   = g.math("POWER", a=t_ramp, b=land_f, loc=(2540, 300))

    # smoothstep(t) = t^2 * (3 - 2t) — smooth S from 0..1
    def _smoothstep(g, t, loc=(0,0)):
        two_t  = g.math("MULTIPLY", a=t, b=2.0, loc=(loc[0],       loc[1]))
        three  = g.math("SUBTRACT", a=3.0, b=two_t, loc=(loc[0]+180, loc[1]))
        tt     = g.math("MULTIPLY", a=t, b=t,    loc=(loc[0]+180, loc[1]-100))
        return g.math("MULTIPLY", a=tt, b=three,  loc=(loc[0]+360, loc[1]-50))

    face_val = _smoothstep(g, t_face, loc=(2720, 500))
    land_val = _smoothstep(g, t_land, loc=(2720, 300))

    # Pick face vs landing by sign of u
    is_landing = g.math("GREATER_THAN", a=u_clamp, b=0.0, loc=(2720, 180))
    profile_raw = g.mix(face_val, land_val, is_landing, data_type='FLOAT', loc=(3180, 400))

    # Lip sharpness — profile^lip raises peak peakiness (1 = no effect, >1 = sharper crest)
    profile_val = g.math("POWER", a=profile_raw, b=gi.outputs["Lip Sharpness"], loc=(3360, 400))

    # Guard: if |u| > 1, profile is out of range; t_ramp clamp handles this → 0
    # smoothstep(0) = 0 so we get 0 outside. Good.

    # ============================================================
    # CROSS-WIDTH MASK  (flat across the rideable width, shoulder taper beyond)
    # ============================================================
    #   rideable_hw      = track_width * width_factor / 2
    #   shoulder_extent  = track_width * (0.10 + taper_amount * 0.50)
    #   mask             = 1 - smoothstep(|p|, rideable_hw, rideable_hw + shoulder)
    #
    # This is FLAT inside the rideable width and only tapers in the outer
    # shoulder zone. No cone-shaped center bias, ever.
    # ============================================================

    rideable_w = g.math("MULTIPLY", a=gi.outputs["Track Width"], b=widthf_f, loc=(1100, 60))
    rideable_hw = g.math("MULTIPLY", a=rideable_w, b=0.5, loc=(1280, 60))
    taper_factor = g.math("MULTIPLY", a=gi.outputs["Taper Amount"], b=0.50, loc=(1100, -60))
    taper_base = g.math("ADD", a=0.10, b=taper_factor, loc=(1280, -60))
    shoulder_extent = g.math("MULTIPLY", a=taper_base, b=gi.outputs["Track Width"], loc=(1460, -60))
    shoulder_end = g.math("ADD", a=rideable_hw, b=shoulder_extent, loc=(1640, 0))
    p_abs = g.math("ABSOLUTE", a=p, loc=(1100, -200))
    mask = g.mapr(p_abs, rideable_hw, shoulder_end, 1.0, 0.0, clamp=True, interp='SMOOTHSTEP', loc=(1820, -100))

    # ============================================================
    # POCKET DIP  (gentle compression scoop on the approach side)
    # ============================================================
    #   Centered at u = -1.0 - pocket_reach; a cosine-shaped bell
    #   depth * 0.5 * (1 + cos(pi * (u - u_pocket_center) / pocket_reach))
    #   for u in [u_center - pocket_reach, u_center + pocket_reach], else 0
    # ============================================================
    # For MVP use a simple sinusoidal bell centered at u = -1.15
    pocket_center = -1.15
    pocket_reach = 0.25
    u_off = g.math("SUBTRACT", a=u_clamp, b=pocket_center, loc=(2540, -250))
    u_norm = g.math("DIVIDE",  a=u_off, b=pocket_reach, loc=(2720, -250))
    u_norm_abs = g.math("ABSOLUTE", a=u_norm, loc=(2900, -250))
    # pocket_bell = max(0, cos(pi/2 * u_norm_abs))^2  — smooth bell, 0 outside [-1,1]
    u_norm_c = g.clampn(u_norm_abs, 0.0, 1.0, loc=(3080, -250))
    half_pi = g.math("MULTIPLY", a=u_norm_c, b=1.5707963, loc=(3260, -250))
    cos_val = g.math("COSINE", a=half_pi, loc=(3440, -250))
    bell = g.math("MULTIPLY", a=cos_val, b=cos_val, loc=(3620, -250))
    pocket_z = g.math("MULTIPLY", a=bell, b=gi.outputs["Pocket Depth"], loc=(3800, -250))
    pocket_z = g.math("MULTIPLY", a=pocket_z, b=-1.0, loc=(3980, -250))  # dip = negative

    # ============================================================
    # BANKING (per-jump)  — only this tilts the cross-section sideways
    # ============================================================
    #   bank_z = p * sin(bank) * profile_val * mask
    #   Gated by profile_val so banking only applies where the jump exists,
    #   gated by mask so it doesn't extend past the track.
    # ============================================================
    bank_sin = g.math("SINE", a=bank_f, loc=(2900, -450))
    bank_z = g.math("MULTIPLY", a=p, b=bank_sin, loc=(3080, -450))
    bank_z = g.math("MULTIPLY", a=bank_z, b=profile_val, loc=(3260, -450))
    bank_z = g.math("MULTIPLY", a=bank_z, b=mask, loc=(3440, -450))

    # ============================================================
    # COMPOSE  — profile raised by height, width-masked, plus pocket and bank
    # ============================================================
    j_z = g.math("MULTIPLY", a=profile_val, b=height_f, loc=(3540, 400))
    j_z = g.math("MULTIPLY", a=j_z, b=mask, loc=(3720, 400))
    # Pocket is applied independently of height (it's a carve, not a lift),
    # but should still respect the rideable mask.
    pocket_masked = g.math("MULTIPLY", a=pocket_z, b=mask, loc=(4160, -250))
    total_z = g.math("ADD", a=j_z, b=pocket_masked, loc=(4340, 100))
    total_z = g.math("ADD", a=total_z, b=bank_z, loc=(4520, 100))

    # Apply to vertex Z
    pos2 = g.n("GeometryNodeInputPosition", loc=(4160, 500))
    px, py, pz = g.sepxyz(pos2.outputs[0], loc=(4340, 500))
    newz = g.math("ADD", a=pz, b=total_z, loc=(4700, 300))
    newpos = g.combxyz(x=px, y=py, z=newz, loc=(4880, 300))
    sp = g.n("GeometryNodeSetPosition", loc=(5060, 100))
    g.link(gi.outputs["Geometry"], sp.inputs["Geometry"])
    g.link(newpos, sp.inputs["Position"])

    # Guard: skip if empty
    ds = g.n("GeometryNodeAttributeDomainSize", loc=(-1100, -300))
    ds.component = 'POINTCLOUD'
    g.link(points, ds.inputs["Geometry"])
    has_pts = g.math("GREATER_THAN", a=ds.outputs["Point Count"], b=0.0, loc=(-900, -300))

    sw = g.n("GeometryNodeSwitch", loc=(5300, 100))
    sw.input_type = 'GEOMETRY'
    try:
        g.link(has_pts, sw.inputs["Switch"])
        g.link(gi.outputs["Geometry"], sw.inputs["False"])
        g.link(sp.outputs["Geometry"], sw.inputs["True"])
        g.link(sw.outputs["Output"], go.inputs["Geometry"])
    except KeyError:
        g.link(has_pts, sw.inputs[0])
        g.link(gi.outputs["Geometry"], sw.inputs[1])
        g.link(sp.outputs["Geometry"], sw.inputs[2])
        g.link(sw.outputs[0], go.inputs["Geometry"])

    go.location = (5600, 100)
    return g.t


def build_surface_group():
    """Layered noise detail masked to the track area: ruts, braking bumps, dirt breakup."""
    g = NG(NG_SURF)
    g.inp("Geometry", "NodeSocketGeometry")
    g.inp("Rut Amount", "NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Braking Bump Amount", "NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Dirt Breakup", "NodeSocketFloat", default=0.05, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Roughness", "NodeSocketFloat", default=0.5, mn=0.0, mx=1.0)
    g.inp("Noise Scale", "NodeSocketFloat", default=3.0, mn=0.01, mx=100.0)
    g.inp("Seed", "NodeSocketInt", default=0, mn=0, mx=10000)
    g.inp("Track Width", "NodeSocketFloat", default=3.0, sub='DISTANCE')
    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-1800, 0))
    go = g.group_output(loc=(1800, 0))

    sd  = _sample_float_attr(g, "mt_signed_dist", loc=(-1500, 200))
    ad  = _sample_float_attr(g, "mt_abs_dist",   loc=(-1500, 0))
    u   = _sample_float_attr(g, "mt_u_at_vert",  loc=(-1500, -200))
    mask = _sample_float_attr(g, "mt_track_mask", loc=(-1500, 400))

    # Base 3D noise for dirt breakup
    pos = g.n("GeometryNodeInputPosition", loc=(-1500, -400))
    noise = g.n("ShaderNodeTexNoise", loc=(-1200, -400))
    noise.noise_dimensions = '3D'
    g.link(pos.outputs[0], noise.inputs["Vector"])
    g.link(gi.outputs["Noise Scale"], noise.inputs["Scale"])
    # Seed offset via W... noise has W only if 4D. Shift coordinate instead:
    seed_f = g.math("MULTIPLY", a=gi.outputs["Seed"], b=7.31, loc=(-1400, -500))
    seed_vec = g.combxyz(x=seed_f, y=seed_f, z=seed_f, loc=(-1280, -500))
    pos_s = g.vmath("ADD", a=pos.outputs[0], b=seed_vec, loc=(-1280, -400))
    g.link(pos_s, noise.inputs["Vector"])

    # Noise centered on 0 (noise output is 0..1)
    noise_c = g.math("SUBTRACT", a=noise.outputs["Fac"], b=0.5, loc=(-980, -400))
    breakup = g.math("MULTIPLY", a=noise_c, b=gi.outputs["Dirt Breakup"], loc=(-780, -400))

    # Ruts: aligned with curve tangent. Use u coordinate (along curve) as a parameter,
    # plus a perpendicular oscillation so ruts form visible tire grooves.
    # rut_z = sin(sd * K) * Rut Amount where K controls rut count across track.
    K_rut = 6.2831  # 2π per meter base — modulated by noise
    rut_amt_x = g.math("MULTIPLY", a=sd, b=K_rut, loc=(-980, 200))
    rut_amt_x = g.math("MULTIPLY", a=rut_amt_x, b=1.5, loc=(-780, 200))  # ~3 ruts across
    rut_cos = g.math("COSINE", a=rut_amt_x, loc=(-580, 200))
    # A rut is only a small dip at the ride line — bias cosine toward depressions
    rut_bias = g.math("MULTIPLY", a=rut_cos, b=-0.5, loc=(-380, 200))
    rut_bias = g.math("SUBTRACT", a=rut_bias, b=0.5, loc=(-200, 200))
    rut_z = g.math("MULTIPLY", a=rut_bias, b=gi.outputs["Rut Amount"], loc=(0, 200))

    # Braking bumps: perpendicular ridges concentrated inside the track
    # b_z = sin(u * along_freq) * Braking Bump Amount * inside_mask
    along_freq = 60.0  # cycles across whole curve (tuned for feel; could expose)
    phase = g.math("MULTIPLY", a=u, b=along_freq, loc=(-980, 0))
    bump_sin = g.math("SINE", a=phase, loc=(-780, 0))
    bump_pos = g.math("MULTIPLY", a=bump_sin, b=0.5, loc=(-580, 0))
    bump_pos = g.math("ADD",      a=bump_pos, b=0.5, loc=(-380, 0))  # 0..1
    b_z = g.math("MULTIPLY", a=bump_pos, b=gi.outputs["Braking Bump Amount"], loc=(-200, 0))
    b_z = g.math("MULTIPLY", a=b_z, b=-1.0, loc=(0, 0))  # ridges that dip down as wash

    # Sum detail, weighted by roughness
    detail = g.math("ADD", a=rut_z, b=b_z, loc=(180, 150))
    detail = g.math("ADD", a=detail, b=breakup, loc=(360, 100))
    detail = g.math("MULTIPLY", a=detail, b=gi.outputs["Roughness"], loc=(540, 100))

    # Gate by track mask so we only deform inside the ride area
    detail = g.math("MULTIPLY", a=detail, b=mask, loc=(720, 100))

    # Apply
    pos2 = g.n("GeometryNodeInputPosition", loc=(720, 300))
    px, py, pz = g.sepxyz(pos2.outputs[0], loc=(900, 300))
    newz = g.math("ADD", a=pz, b=detail, loc=(1080, 200))
    newpos = g.combxyz(x=px, y=py, z=newz, loc=(1260, 250))
    sp = g.n("GeometryNodeSetPosition", loc=(1440, 100))
    g.link(gi.outputs["Geometry"], sp.inputs["Geometry"])
    g.link(newpos, sp.inputs["Position"])

    g.link(sp.outputs["Geometry"], go.inputs["Geometry"])
    return g.t


def build_master_group():
    """The only modifier the user assigns. Internally chains all layers."""
    g = NG(NG_MASTER)

    # --- Geometry / inputs ---
    g.inp("Geometry",      "NodeSocketGeometry")
    g.inp("Curve Object",  "NodeSocketObject", desc="Center spline (the track path)")

    # Layer 1
    g.inp("Curve Samples", "NodeSocketInt", default=512, mn=16, mx=8192)
    g.inp("Ray Distance",  "NodeSocketFloat", default=1000.0, mn=0.1, sub='DISTANCE')
    g.inp("Height Offset", "NodeSocketFloat", default=0.02, sub='DISTANCE')
    g.inp("Smoothing",     "NodeSocketInt", default=2, mn=0, mx=10)

    # Layer 2/3
    g.inp("Track Width",     "NodeSocketFloat", default=3.0, mn=0.1, mx=50.0, sub='DISTANCE')
    g.inp("Blend Width",     "NodeSocketFloat", default=2.5, mn=0.0, mx=50.0, sub='DISTANCE')
    g.inp("Carve Depth",     "NodeSocketFloat", default=0.3, mn=0.0, mx=20.0, sub='DISTANCE')
    g.inp("Falloff Sharpness","NodeSocketFloat", default=2.0, mn=0.1, mx=8.0)
    g.inp("Flatten Strength","NodeSocketFloat", default=1.0, mn=0.0, mx=1.0)

    # Layer 4
    g.inp("Banking Amount",  "NodeSocketFloat", default=0.0, mn=-2.0, mx=2.0)
    g.inp("Banking Falloff", "NodeSocketFloat", default=1.0, mn=0.1, mx=8.0)

    # Layer 5
    g.inp("Berm Markers",    "NodeSocketCollection", desc="Collection of empty objects marking berm locations")
    g.inp("Berm Height",     "NodeSocketFloat", default=0.5, mn=0.0, mx=10.0, sub='DISTANCE')
    g.inp("Berm Falloff",    "NodeSocketFloat", default=4.0, mn=0.1, mx=50.0, sub='DISTANCE')
    g.inp("Berm Threshold",  "NodeSocketFloat", default=0.3, mn=0.0, mx=1.0)
    g.inp("Berm Sharpness",  "NodeSocketFloat", default=2.0, mn=0.5, mx=8.0)
    g.inp("Berm Lip",        "NodeSocketFloat", default=0.15, mn=0.0, mx=1.0)
    g.inp("Berm Side",       "NodeSocketFloat", default=1.0, mn=-1.0, mx=1.0)

    # Layer 6 — jumps built as side-profile extrusion across the track width
    g.inp("Jump Markers",    "NodeSocketCollection", desc="Collection of JumpRig empties")
    g.inp("Jump Length",     "NodeSocketFloat", default=6.0, mn=0.5, mx=60.0, sub='DISTANCE')
    g.inp("Jump Height",     "NodeSocketFloat", default=1.5, mn=0.0, mx=20.0, sub='DISTANCE')
    g.inp("Face Steepness",  "NodeSocketFloat", default=1.5, mn=0.3, mx=5.0)
    g.inp("Landing Steepness","NodeSocketFloat", default=2.0, mn=0.3, mx=5.0)
    g.inp("Width Taper",     "NodeSocketFloat", default=1.0, mn=0.1, mx=3.0,
          desc="Width factor (multiplier vs track width) — used as fallback for jumps with default scale.y")
    g.inp("Lip Sharpness",   "NodeSocketFloat", default=1.0, mn=0.1, mx=4.0,
          desc="Peak peakiness — 1 = none, >1 = sharper crest")
    g.inp("Crest Width",     "NodeSocketFloat", default=0.15, mn=0.0, mx=0.95,
          desc="Flat plateau width as a fraction of the jump length (tabletop=0.3+, peaked=0)")
    g.inp("Pocket Depth",    "NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE',
          desc="Extra carve in front of the face base, like a compression scoop")
    g.inp("Hip Angle",       "NodeSocketFloat", default=0.0, mn=-1.5, mx=1.5, sub='ANGLE',
          desc="Rotates the jump axis off the curve tangent for hip/angled takeoffs")
    g.inp("Taper Amount",    "NodeSocketFloat", default=0.2, mn=0.0, mx=1.0,
          desc="Softness of the outer shoulder only — the cross-section stays flat inside the rideable width")

    # Layer 7
    g.inp("Rut Amount",         "NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Braking Bump Amount","NodeSocketFloat", default=0.0, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Dirt Breakup",       "NodeSocketFloat", default=0.05, mn=0.0, mx=2.0, sub='DISTANCE')
    g.inp("Roughness",          "NodeSocketFloat", default=0.5, mn=0.0, mx=1.0)
    g.inp("Noise Scale",        "NodeSocketFloat", default=3.0, mn=0.01, mx=100.0)
    g.inp("Surface Seed",       "NodeSocketInt", default=0, mn=0, mx=10000)

    g.out("Geometry", "NodeSocketGeometry")

    gi = g.group_input(loc=(-2400, 0))
    go = g.group_output(loc=(2600, 0))

    # Fetch Curve Object → geometry
    obj_info = g.n("GeometryNodeObjectInfo", loc=(-2100, -200))
    obj_info.transform_space = 'RELATIVE'
    g.link(gi.outputs["Curve Object"], obj_info.inputs["Object"])

    # --- Layer 1: project curve onto terrain ---
    proj = g.call_group(NG_PROJECT, loc=(-1800, 0))
    g.link(gi.outputs["Geometry"], proj.inputs["Terrain"])
    g.link(obj_info.outputs["Geometry"], proj.inputs["Curve"])
    g.link(gi.outputs["Curve Samples"], proj.inputs["Samples"])
    g.link(gi.outputs["Ray Distance"], proj.inputs["Ray Distance"])
    g.link(gi.outputs["Height Offset"], proj.inputs["Height Offset"])
    g.link(gi.outputs["Smoothing"], proj.inputs["Smoothing"])

    # --- Layer 2: compute distance field on terrain (stores mt_signed_dist etc.)
    dist = g.call_group(NG_DIST, loc=(-1400, 0))
    g.link(gi.outputs["Geometry"], dist.inputs["Geometry"])
    g.link(proj.outputs["Projected Points"], dist.inputs["Projected Points"])

    # --- Layer 3+4: Carve + Banking
    carve = g.call_group(NG_CARVE, loc=(-1000, 0))
    g.link(dist.outputs["Geometry"], carve.inputs["Geometry"])
    for k in ("Track Width","Blend Width","Carve Depth","Falloff Sharpness",
              "Flatten Strength","Banking Amount","Banking Falloff"):
        g.link(gi.outputs[k], carve.inputs[k])

    # --- Layer 5: Berms
    berms = g.call_group(NG_BERMS, loc=(-600, 0))
    g.link(carve.outputs["Geometry"], berms.inputs["Geometry"])
    for k in ("Berm Markers","Berm Height","Berm Falloff","Berm Threshold",
              "Berm Sharpness","Berm Lip","Berm Side","Track Width"):
        g.link(gi.outputs[k], berms.inputs[k])

    # --- Layer 6: Jumps (side-profile extrusion)
    jumps = g.call_group(NG_JUMPS, loc=(-200, 0))
    g.link(berms.outputs["Geometry"], jumps.inputs["Geometry"])
    for k in ("Jump Markers","Jump Length","Jump Height","Face Steepness",
              "Landing Steepness","Width Taper","Track Width","Lip Sharpness",
              "Crest Width","Pocket Depth","Hip Angle","Taper Amount"):
        g.link(gi.outputs[k], jumps.inputs[k])

    # --- Layer 7: Surface Detail
    surf = g.call_group(NG_SURF, loc=(200, 0))
    g.link(jumps.outputs["Geometry"], surf.inputs["Geometry"])
    g.link(gi.outputs["Rut Amount"], surf.inputs["Rut Amount"])
    g.link(gi.outputs["Braking Bump Amount"], surf.inputs["Braking Bump Amount"])
    g.link(gi.outputs["Dirt Breakup"], surf.inputs["Dirt Breakup"])
    g.link(gi.outputs["Roughness"], surf.inputs["Roughness"])
    g.link(gi.outputs["Noise Scale"], surf.inputs["Noise Scale"])
    g.link(gi.outputs["Surface Seed"], surf.inputs["Seed"])
    g.link(gi.outputs["Track Width"], surf.inputs["Track Width"])

    g.link(surf.outputs["Geometry"], go.inputs["Geometry"])
    return g.t


def build_all_node_groups():
    """Build in dependency order: leaves first, master last."""
    build_project_group()
    build_distance_field_group()
    build_carve_group()
    build_berms_group()
    build_jumps_group()
    build_surface_group()
    build_master_group()


# =============================================================================
# Property group — scene-wide settings
# =============================================================================

class MotoTrackSettings(PropertyGroup):
    terrain: PointerProperty(name="Terrain", type=bpy.types.Object, description="Terrain mesh to carve")
    curve:   PointerProperty(name="Curve",   type=bpy.types.Object, description="Centerline spline")
    berm_collection: PointerProperty(name="Berm Markers", type=bpy.types.Collection)
    jump_collection: PointerProperty(name="Jump Markers", type=bpy.types.Collection)

    # Convenience demo size for Setup Demo
    demo_terrain_size: FloatProperty(name="Demo Terrain Size", default=100.0, min=10.0, max=1000.0)
    demo_terrain_res:  IntProperty(name="Demo Terrain Resolution", default=256, min=16, max=2048)


# =============================================================================
# Operators
# =============================================================================

def _ensure_collection(name, parent=None):
    c = bpy.data.collections.get(name)
    if c is None:
        c = bpy.data.collections.new(name)
        (parent or bpy.context.scene.collection).children.link(c)
    return c


def _get_or_create_marker(coll, name, location):
    o = bpy.data.objects.get(name)
    if o is None:
        o = bpy.data.objects.new(name, None)
        o.empty_display_type = 'SPHERE'
        coll.objects.link(o)
    else:
        # move it back into coll if it drifted
        for c in list(o.users_collection):
            if c is not coll:
                c.objects.unlink(o)
        if o.name not in coll.objects:
            coll.objects.link(o)
    o.location = location
    return o


class MT_OT_build_nodegroups(Operator):
    bl_idname = "mototrack.build_nodegroups"
    bl_label = "Build / Rebuild Node Groups"
    bl_description = "(Re)create all MotoTrack node groups from code"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        build_all_node_groups()
        self.report({'INFO'}, "MotoTrack node groups built")
        return {'FINISHED'}


class MT_OT_setup_track(Operator):
    bl_idname = "mototrack.setup_track"
    bl_label = "Setup Track"
    bl_description = "Add / update the MotoTrack modifier on the terrain and hook the curve"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        if s.terrain is None or s.terrain.type != 'MESH':
            self.report({'ERROR'}, "Assign a mesh Terrain first")
            return {'CANCELLED'}
        if s.curve is None or s.curve.type != 'CURVE':
            self.report({'ERROR'}, "Assign a Curve object first")
            return {'CANCELLED'}

        build_all_node_groups()

        terrain = s.terrain
        # Find or add modifier
        mod = None
        for m in terrain.modifiers:
            if m.type == 'NODES' and m.node_group and m.node_group.name == NG_MASTER:
                mod = m
                break
        if mod is None:
            mod = terrain.modifiers.new("MotoTrack", type='NODES')
            mod.node_group = bpy.data.node_groups[NG_MASTER]

        # Assign inputs by identifier
        ng = mod.node_group
        def set_input(name, value):
            for it in ng.interface.items_tree:
                if it.item_type == 'SOCKET' and it.in_out == 'INPUT' and it.name == name:
                    try:
                        mod[it.identifier] = value
                    except Exception as e:
                        print(f"MotoTrack: couldn't set {name}: {e}")
                    return
        set_input("Curve Object", s.curve)

        # Ensure berm/jump collections exist, auto-create if missing
        if s.berm_collection is None:
            s.berm_collection = _ensure_collection("MT_Berm_Markers")
        if s.jump_collection is None:
            s.jump_collection = _ensure_collection("MT_Jump_Markers")
        set_input("Berm Markers", s.berm_collection)
        set_input("Jump Markers", s.jump_collection)

        # Force redraw
        terrain.update_tag()
        context.view_layer.update()
        self.report({'INFO'}, f"MotoTrack modifier set on '{terrain.name}'")
        return {'FINISHED'}


class MT_OT_reset_params(Operator):
    bl_idname = "mototrack.reset_params"
    bl_label = "Reset To Defaults"
    bl_description = "Reset all modifier inputs to their defaults"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        if s.terrain is None:
            return {'CANCELLED'}
        for m in s.terrain.modifiers:
            if m.type == 'NODES' and m.node_group and m.node_group.name == NG_MASTER:
                ng = m.node_group
                for it in ng.interface.items_tree:
                    if it.item_type == 'SOCKET' and it.in_out == 'INPUT':
                        try:
                            if hasattr(it, 'default_value') and it.default_value is not None:
                                m[it.identifier] = it.default_value
                        except Exception:
                            pass
        s.terrain.update_tag()
        return {'FINISHED'}


def _evaluate_curve_points(curve_obj, min_samples_per_segment=16):
    """Return a list of world-space points along the curve.

    We fall back to a direct Bezier / NURBS evaluation because in Blender 5.1
    `bpy.data.meshes.new_from_object` for a curve without bevel/extrude returns
    an empty mesh. Using `mathutils.geometry.interpolate_bezier` avoids that.
    """
    from mathutils import geometry
    data = curve_obj.data
    mw = curve_obj.matrix_world
    pts = []
    for spline in data.splines:
        if spline.type == 'BEZIER':
            bp = spline.bezier_points
            res = max(min_samples_per_segment, spline.resolution_u)
            n = len(bp)
            for i in range(n - (0 if spline.use_cyclic_u else 1)):
                j = (i + 1) % n
                p0 = bp[i].co;        h0 = bp[i].handle_right
                p1 = bp[j].co;        h1 = bp[j].handle_left
                seg = geometry.interpolate_bezier(p0, h0, h1, p1, res)
                pts.extend(seg if (i == 0 or not pts) else seg[1:])
        elif spline.type in {'POLY', 'NURBS'}:
            for p in spline.points:
                pts.append(p.co.xyz)
    return [mw @ Vector(p) for p in pts]


def _nearest_point_on_curve(curve_obj, world_pt):
    """Return a world-space point on the curve nearest to world_pt."""
    pts = _evaluate_curve_points(curve_obj)
    best = None
    best_d = 1e18
    for wp in pts:
        d = (wp - Vector(world_pt)).length
        if d < best_d:
            best_d = d
            best = wp.copy()
    return best if best is not None else Vector(world_pt)


class MT_OT_add_berm(Operator):
    bl_idname = "mototrack.add_berm"
    bl_label = "Add Berm Marker"
    bl_description = "Drop a berm marker at the 3D cursor (snaps onto curve + terrain)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        if s.curve is None:
            self.report({'ERROR'}, "Assign a curve first")
            return {'CANCELLED'}
        if s.berm_collection is None:
            s.berm_collection = _ensure_collection("MT_Berm_Markers")
        loc = _nearest_point_on_curve(s.curve, context.scene.cursor.location)
        # Project onto terrain if available
        if s.terrain is not None:
            loc = _raycast_terrain(s.terrain, loc) or loc
        idx = len([o for o in s.berm_collection.objects if o.name.startswith("Berm_")]) + 1
        name = f"Berm_{idx:03d}"
        _get_or_create_marker(s.berm_collection, name, loc)
        if s.terrain:
            s.terrain.update_tag()
        return {'FINISHED'}


# =============================================================================
# Jump system — presets, rigs, live editing
# =============================================================================
#
# Each jump marker in MT_Jump_Markers is an Empty whose transform encodes the
# jump shape:
#   location                  = world position on the spline
#   scale.x                   = length    (m)
#   scale.y                   = width factor (× track width)
#   scale.z                   = height    (m)
#   rotation_euler.x          = face steepness    (exponent, 0.3..5)
#   rotation_euler.y          = landing steepness (exponent, 0.3..5)
#   rotation_euler.z          = banking tilt      (radians)
#
# The geometry-nodes Jumps sub-group reads these via Instance Scale / Rotation,
# so every jump is independently shaped in real time.
#
# Numbers below are based on real MX / SX jump specifications: roughly a 2:1
# run:rise ratio for SX-grade jumps, 3:1 for amateur / outdoor, and size
# ranges per the ThumperTalk / VitalMX jump-sizing guides.
# =============================================================================

def _make_jump_specs(length, width_f, height, face, land, bank=0.0):
    """Return a (scale, euler) pair for a jump marker."""
    return (length, width_f, height), (face, land, bank)


# Each preset is tuned from real MX / SX side profiles. Width factor 1.0 means
# the jump exactly fills the rideable track width (no cross-section taper until
# the shoulder). Crest Width is the flat plateau across the TOP (along-travel).
# Pocket Depth is the approach-side compression scoop.
JUMP_PRESETS = {
    # key: (display_name, icon, (scale_xyz), (euler_xyz), description, {globals})
    'TABLETOP'     : ("Tabletop",       'MESH_PLANE',    (10.0, 1.00, 1.30), (1.20, 1.30, 0.00),
                      "Flat-topped jump — gentle approach, long flat table, easy landing. Ratio 2.5–3:1.",
                      {'Crest Width': 0.40, 'Lip Sharpness': 1.0, 'Pocket Depth': 0.05,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
    'DOUBLE'       : ("Double",         'MOD_ARRAY',     ( 8.0, 1.00, 1.60), (1.10, 1.20, 0.00),
                      "Two-peak rhythm, clear both. Narrow crest, smooth face and landing.",
                      {'Crest Width': 0.08, 'Lip Sharpness': 1.1, 'Pocket Depth': 0.05,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
    'TRIPLE'       : ("Triple (MX)",    'CON_TRACKTO',   (15.0, 1.00, 2.30), (1.00, 1.15, 0.00),
                      "Outdoor triple — 2.5:1, gentle peak. Rider clears three jumps.",
                      {'Crest Width': 0.06, 'Lip Sharpness': 1.0, 'Pocket Depth': 0.08,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.20}),
    'SX_TRIPLE'    : ("SX Triple",      'CON_LOCKTRACK', (20.0, 1.00, 3.00), (0.90, 1.00, 0.00),
                      "Supercross triple — 65ft long, 2:1, sharp faces.",
                      {'Crest Width': 0.05, 'Lip Sharpness': 1.3, 'Pocket Depth': 0.12,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
    'STEP_UP'      : ("Step Up",        'SORT_ASC',      ( 7.0, 1.00, 1.80), (0.80, 2.60, 0.00),
                      "Low mellow face, sharp steep landing — rises into a tabletop.",
                      {'Crest Width': 0.15, 'Lip Sharpness': 1.0, 'Pocket Depth': 0.04,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
    'STEP_DOWN'    : ("Step Down",      'SORT_DESC',     ( 7.0, 1.00, 1.70), (2.60, 0.80, 0.00),
                      "Steep face, shallow landing — drops off a tabletop onto flat.",
                      {'Crest Width': 0.15, 'Lip Sharpness': 1.0, 'Pocket Depth': 0.08,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
    'ROLLER'       : ("Roller Lane",    'FORCE_WIND',    ( 4.5, 1.00, 0.70), (1.50, 1.50, 0.00),
                      "Low rolling bump. Place several in a line for a roller section.",
                      {'Crest Width': 0.15, 'Lip Sharpness': 0.9, 'Pocket Depth': 0.00,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.10}),
    'HIP'          : ("Hip Jump",       'GIZMO',         ( 9.0, 1.20, 1.80), (1.10, 1.30, 0.00),
                      "Angled takeoff — the face is rotated off the curve by Hip Angle.",
                      {'Crest Width': 0.12, 'Lip Sharpness': 1.1, 'Pocket Depth': 0.05,
                       'Hip Angle': 0.45, 'Shoulder Taper': 0.20}),
    'WALL'         : ("Wall Jump",      'BOIDS',         ( 5.0, 1.00, 2.40), (1.00, 3.50, 0.00),
                      "Near-vertical landing face. Extreme SX feature.",
                      {'Crest Width': 0.04, 'Lip Sharpness': 1.5, 'Pocket Depth': 0.15,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.10}),
    'PEAKED'       : ("Peaked Lip",     'LIGHT_SPOT',    ( 7.0, 1.00, 1.70), (2.00, 2.00, 0.00),
                      "Sharp pointed crest, no flat top. Classic SX kicker.",
                      {'Crest Width': 0.00, 'Lip Sharpness': 1.6, 'Pocket Depth': 0.08,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.10}),
    'MELLOW'       : ("Mellow Double",  'OUTLINER_OB_LIGHT', (14.0, 1.00, 1.30), (1.30, 1.50, 0.00),
                      "Long gentle outdoor double, forgiving take-off.",
                      {'Crest Width': 0.10, 'Lip Sharpness': 0.9, 'Pocket Depth': 0.04,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.20}),
    'POCKETED'     : ("Pocket Jump",    'NORMALIZE_FCURVES',( 5.5, 1.00, 1.60), (2.20, 1.30, 0.00),
                      "Deep compression scoop right before a sharp lip.",
                      {'Crest Width': 0.05, 'Lip Sharpness': 1.4, 'Pocket Depth': 0.35,
                       'Hip Angle': 0.0, 'Taper Amount': 0.12}),
    'DRAGON'       : ("Dragon Back",    'RNDCURVE',      (18.0, 1.00, 1.70), (1.40, 1.50, 0.00),
                      "Long rolling crest — set Crest Width wide for the flat section.",
                      {'Crest Width': 0.55, 'Lip Sharpness': 0.8, 'Pocket Depth': 0.05,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.20}),
    'ASYM'         : ("Asymmetric",     'UV_SYNC_SELECT',( 9.0, 1.00, 1.70), (1.10, 2.20, 0.15),
                      "Gentle face, steep landing, slight banking — off-camber corner exit.",
                      {'Crest Width': 0.08, 'Lip Sharpness': 1.1, 'Pocket Depth': 0.05,
                       'Hip Angle': 0.0, 'Shoulder Taper': 0.15}),
}


def _jump_rig_setup(obj, scale_xyz, euler_xyz, jump_type='CUSTOM'):
    """Apply shape data to a jump marker empty."""
    obj.empty_display_type = 'ARROWS'
    obj.empty_display_size = max(scale_xyz[0], scale_xyz[2]) * 0.5
    obj.show_in_front = True
    # Transform channels encode the shape
    obj.scale = scale_xyz
    obj.rotation_euler = euler_xyz
    # Helpful custom props for downstream UX
    obj["mt_jump_type"] = jump_type
    obj["mt_is_jump_rig"] = True


def _auto_orient_along_curve(obj, curve_obj):
    """Set obj's Z rotation so its +X points along the curve tangent at the nearest point."""
    if curve_obj is None or curve_obj.type != 'CURVE':
        return
    deps = bpy.context.evaluated_depsgraph_get()
    evc = curve_obj.evaluated_get(deps)
    mesh = bpy.data.meshes.new_from_object(evc, preserve_all_data_layers=False, depsgraph=deps)
    try:
        mw = curve_obj.matrix_world
        verts = [mw @ v.co for v in mesh.vertices]
        if len(verts) < 2:
            return
        # find nearest vertex
        target = Vector(obj.location)
        best = 0; best_d = 1e18
        for i, v in enumerate(verts):
            d = (v - target).length
            if d < best_d:
                best_d = d; best = i
        # tangent = next - prev
        i0 = max(best - 1, 0)
        i1 = min(best + 1, len(verts) - 1)
        tan = (verts[i1] - verts[i0])
        tan.z = 0
        if tan.length < 1e-6:
            return
        tan.normalize()
        # Preserve existing X rotation (face_steep encoded) and Y (land_steep)
        # Only set banking Z delta? Actually we need to bake the orientation
        # into Z of the empty so the ARROWS display points along the track.
        # But we're ALSO using rotation.x/y/z to encode face/land/bank.
        # Conflict! — instead, keep the rig axis-aligned with world and let
        # the node graph align the profile to mt_nearest_tan (already does).
        # So we DO NOT write to rotation_euler here. This function is a hook
        # for future use (e.g. if we add a visible axis helper).
        pass
    finally:
        bpy.data.meshes.remove(mesh)


def _push_preset_globals(terrain, globals_dict):
    """Push preset's global modifier values to the MotoTrack modifier on terrain."""
    if terrain is None:
        return
    for m in terrain.modifiers:
        if m.type == 'NODES' and m.node_group and m.node_group.name == NG_MASTER:
            ng = m.node_group
            for name, val in globals_dict.items():
                for it in ng.interface.items_tree:
                    if it.item_type == 'SOCKET' and it.in_out == 'INPUT' and it.name == name:
                        try:
                            m[it.identifier] = val
                        except Exception as e:
                            print(f"MotoTrack: couldn't set global {name}: {e}")
                        break
            return


class MT_OT_add_jump(Operator):
    bl_idname = "mototrack.add_jump"
    bl_label = "Add Jump Marker"
    bl_description = "Drop a jump rig at the 3D cursor (snaps onto curve + terrain). Default preset: Tabletop"
    bl_options = {'REGISTER', 'UNDO'}

    preset: EnumProperty(
        name="Preset",
        items=[(k, v[0], v[4], v[1], i) for i, (k, v) in enumerate(JUMP_PRESETS.items())],
        default='TABLETOP',
    )

    def execute(self, context):
        s = context.scene.mototrack
        if s.curve is None:
            self.report({'ERROR'}, "Assign a curve first")
            return {'CANCELLED'}
        if s.jump_collection is None:
            s.jump_collection = _ensure_collection("MT_Jump_Markers")
        loc = _nearest_point_on_curve(s.curve, context.scene.cursor.location)
        if s.terrain is not None:
            loc = _raycast_terrain(s.terrain, loc) or loc
        idx = len([o for o in s.jump_collection.objects if o.name.startswith("Jump_")]) + 1
        p = JUMP_PRESETS[self.preset]
        name = f"Jump_{idx:03d}_{p[0].replace(' ', '')}"
        mk = _get_or_create_marker(s.jump_collection, name, loc)
        _jump_rig_setup(mk, p[2], p[3], jump_type=self.preset)

        # Push preset globals to the modifier so the profile shape matches
        if len(p) >= 6 and p[5]:
            _push_preset_globals(s.terrain, p[5])

        bpy.ops.object.select_all(action='DESELECT')
        mk.select_set(True)
        context.view_layer.objects.active = mk

        if s.terrain:
            s.terrain.update_tag()
        return {'FINISHED'}


class MT_OT_apply_jump_preset(Operator):
    bl_idname = "mototrack.apply_jump_preset"
    bl_label = "Apply Preset"
    bl_description = "Apply a jump preset to the active jump rig (also updates global shape settings)"
    bl_options = {'REGISTER', 'UNDO'}

    preset: EnumProperty(
        name="Preset",
        items=[(k, v[0], v[4], v[1], i) for i, (k, v) in enumerate(JUMP_PRESETS.items())],
        default='TABLETOP',
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.get("mt_is_jump_rig", False)

    def execute(self, context):
        obj = context.active_object
        p = JUMP_PRESETS[self.preset]
        _jump_rig_setup(obj, p[2], p[3], jump_type=self.preset)
        if len(p) >= 6 and p[5]:
            _push_preset_globals(context.scene.mototrack.terrain, p[5])
        if context.scene.mototrack.terrain:
            context.scene.mototrack.terrain.update_tag()
        self.report({'INFO'}, f"Applied preset: {p[0]}")
        return {'FINISHED'}


class MT_OT_add_whoops_series(Operator):
    bl_idname = "mototrack.add_whoops"
    bl_label = "Add Whoops Section"
    bl_description = "Drop a series of small whoops at evenly-spaced points along the curve from the 3D cursor"
    bl_options = {'REGISTER', 'UNDO'}

    count: IntProperty(name="Count", default=6, min=2, max=30)
    spacing: FloatProperty(name="Spacing (m)", default=2.0, min=0.5, max=20.0, subtype='DISTANCE')
    height: FloatProperty(name="Height (m)", default=0.35, min=0.05, max=2.0, subtype='DISTANCE')
    length: FloatProperty(name="Length (m)", default=1.8, min=0.3, max=10.0, subtype='DISTANCE')

    def execute(self, context):
        s = context.scene.mototrack
        if s.curve is None:
            self.report({'ERROR'}, "Assign a curve first")
            return {'CANCELLED'}
        if s.jump_collection is None:
            s.jump_collection = _ensure_collection("MT_Jump_Markers")

        # Gather curve verts for arc-length walking (manual evaluation for 5.1 compat)
        verts = _evaluate_curve_points(s.curve)
        if len(verts) < 2:
            return {'CANCELLED'}

        lens = [0.0]
        for i in range(1, len(verts)):
            lens.append(lens[-1] + (verts[i] - verts[i - 1]).length)
        total = lens[-1]

        # Starting arc position = nearest curve distance to 3D cursor
        cursor = context.scene.cursor.location
        start_best = 0; best_d = 1e18
        for i, v in enumerate(verts):
            d = (v - cursor).length
            if d < best_d:
                best_d = d; start_best = i
        start_s = lens[start_best]

        placed = 0
        base_idx = len([o for o in s.jump_collection.objects if o.name.startswith("Jump_")])
        for k in range(self.count):
            s_target = start_s + k * self.spacing
            if s_target > total:
                break
            # find segment
            j = 1
            while j < len(lens) and lens[j] < s_target: j += 1
            j = min(j, len(verts) - 1)
            f = (s_target - lens[j - 1]) / max(1e-9, lens[j] - lens[j - 1])
            p = verts[j - 1].lerp(verts[j], f)
            if s.terrain is not None:
                hp = _raycast_terrain(s.terrain, p)
                if hp: p = hp
            name = f"Jump_{base_idx + k + 1:03d}_Whoop"
            mk = _get_or_create_marker(s.jump_collection, name, p)
            _jump_rig_setup(mk, (self.length, 1.10, self.height), (1.70, 1.70, 0.0), jump_type='WHOOP')
            placed += 1

        if s.terrain: s.terrain.update_tag()
        self.report({'INFO'}, f"Placed {placed} whoops")
        return {'FINISHED'}


class MT_OT_snap_jumps_to_terrain(Operator):
    bl_idname = "mototrack.snap_jumps_to_terrain"
    bl_label = "Snap Jumps to Terrain"
    bl_description = "Re-project all jump markers straight down onto the terrain"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        if s.terrain is None or s.jump_collection is None:
            return {'CANCELLED'}
        for o in s.jump_collection.objects:
            hp = _raycast_terrain(s.terrain, Vector(o.location))
            if hp: o.location = hp
        s.terrain.update_tag()
        return {'FINISHED'}


class MT_OT_duplicate_jump(Operator):
    bl_idname = "mototrack.duplicate_jump"
    bl_label = "Duplicate Jump"
    bl_description = "Duplicate the active jump rig and offset it along the curve"
    bl_options = {'REGISTER', 'UNDO'}

    offset: FloatProperty(name="Along-curve offset (m)", default=8.0, subtype='DISTANCE')

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.get("mt_is_jump_rig", False)

    def execute(self, context):
        src = context.active_object
        s = context.scene.mototrack
        if s.curve is None or s.jump_collection is None:
            return {'CANCELLED'}
        # advance along curve (manual evaluation for 5.1 compat)
        verts = _evaluate_curve_points(s.curve)
        if len(verts) < 2:
            return {'CANCELLED'}
        lens = [0.0]
        for i in range(1, len(verts)):
            lens.append(lens[-1] + (verts[i] - verts[i-1]).length)
        total = lens[-1]
        # find starting s
        best = 0; bd = 1e18
        for i, v in enumerate(verts):
            d = (v - Vector(src.location)).length
            if d < bd: bd = d; best = i
        s_target = min(lens[best] + self.offset, total)
        j = 1
        while j < len(lens) and lens[j] < s_target: j += 1
        j = min(j, len(verts) - 1)
        f = (s_target - lens[j-1]) / max(1e-9, lens[j]-lens[j-1])
        new_pos = verts[j-1].lerp(verts[j], f)
        if s.terrain:
            hp = _raycast_terrain(s.terrain, new_pos)
            if hp: new_pos = hp
        # Create copy
        idx = len([o for o in s.jump_collection.objects if o.name.startswith("Jump_")]) + 1
        name = f"Jump_{idx:03d}_{src.get('mt_jump_type', 'COPY')}"
        new_obj = bpy.data.objects.new(name, None)
        s.jump_collection.objects.link(new_obj)
        _jump_rig_setup(new_obj, tuple(src.scale), tuple(src.rotation_euler),
                        jump_type=src.get('mt_jump_type', 'CUSTOM'))
        new_obj.location = new_pos
        bpy.ops.object.select_all(action='DESELECT')
        new_obj.select_set(True)
        context.view_layer.objects.active = new_obj
        if s.terrain: s.terrain.update_tag()
        return {'FINISHED'}


def _raycast_terrain(terrain_obj, world_pt, up=1000.0):
    """Raycast straight down onto terrain_obj from (xy, up). Returns world hit or None.

    In Blender 5.1 `Object.ray_cast` can fail with "no evaluated mesh data" when
    the object has geometry-node modifiers, so we build a BVH from the evaluated
    mesh instead — more reliable across Blender versions.
    """
    from mathutils.bvhtree import BVHTree
    deps = bpy.context.evaluated_depsgraph_get()
    eval_terrain = terrain_obj.evaluated_get(deps)
    # Prefer explicit to_mesh which works with GN modifiers
    try:
        tmp_mesh = eval_terrain.to_mesh(preserve_all_data_layers=False, depsgraph=deps)
    except Exception:
        tmp_mesh = None
    # Fall back to the already-evaluated mesh data
    mesh = tmp_mesh or (eval_terrain.data if isinstance(eval_terrain.data, bpy.types.Mesh) else None)
    if mesh is None:
        return None
    try:
        mw = eval_terrain.matrix_world
        mwi = mw.inverted()
        origin_local = mwi @ Vector((world_pt.x, world_pt.y, world_pt.z + up))
        dir_local = (mwi.to_3x3() @ Vector((0.0, 0.0, -1.0)))
        if dir_local.length < 1e-9:
            return None
        dir_local.normalize()

        polys = [list(p.vertices) for p in mesh.polygons]
        verts = [v.co.copy() for v in mesh.vertices]
        if not polys:
            return None
        bvh = BVHTree.FromPolygons(verts, polys)
        hit = bvh.ray_cast(origin_local, dir_local, up * 2.0)
        if not hit or hit[0] is None:
            return None
        hit_local = hit[0]
        return mw @ hit_local
    finally:
        if tmp_mesh is not None:
            try:
                eval_terrain.to_mesh_clear()
            except Exception:
                pass


class MT_OT_bake_track(Operator):
    bl_idname = "mototrack.bake_track"
    bl_label = "Bake Track (Apply)"
    bl_description = "Apply the MotoTrack modifier permanently to the terrain"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        terrain = s.terrain
        if terrain is None:
            self.report({'ERROR'}, "Assign terrain first")
            return {'CANCELLED'}
        active = context.view_layer.objects.active
        context.view_layer.objects.active = terrain
        for m in list(terrain.modifiers):
            if m.type == 'NODES' and m.node_group and m.node_group.name == NG_MASTER:
                try:
                    bpy.ops.object.modifier_apply(modifier=m.name)
                except RuntimeError as e:
                    self.report({'ERROR'}, f"Apply failed: {e}")
                    context.view_layer.objects.active = active
                    return {'CANCELLED'}
                break
        context.view_layer.objects.active = active
        self.report({'INFO'}, "Track baked into mesh")
        return {'FINISHED'}


class MT_OT_setup_demo(Operator):
    bl_idname = "mototrack.setup_demo"
    bl_label = "Setup Demo Scene"
    bl_description = "Spawn a ready-to-go scene with terrain + hilly bumps + demo curve + the MotoTrack modifier"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        s = context.scene.mototrack
        size = s.demo_terrain_size
        res  = s.demo_terrain_res

        # Terrain grid
        bpy.ops.mesh.primitive_grid_add(size=size, x_subdivisions=res, y_subdivisions=res, location=(0, 0, 0))
        terrain = context.active_object
        terrain.name = "MT_Terrain"

        # Apply hilly displacement via a Displace modifier for visible terrain
        tex = bpy.data.textures.get("MT_DemoTex") or bpy.data.textures.new("MT_DemoTex", type='CLOUDS')
        tex.noise_scale = size / 6.0
        disp = terrain.modifiers.new("MT_Hills", type='DISPLACE')
        disp.texture = tex
        disp.strength = max(1.0, size / 25.0)
        # Apply
        context.view_layer.objects.active = terrain
        bpy.ops.object.modifier_apply(modifier=disp.name)
        bpy.ops.object.shade_smooth()

        # Curve — a simple figure-like loop
        bpy.ops.curve.primitive_bezier_circle_add(radius=size * 0.28, location=(0, 0, 2.0))
        curve = context.active_object
        curve.name = "MT_Centerline"
        # Make it more interesting: edit it slightly into a bean shape via handle offsets
        cu = curve.data
        for i, p in enumerate(cu.splines[0].bezier_points):
            off = math.sin(i) * size * 0.05
            p.co.x += off
            p.handle_left.x += off
            p.handle_right.x += off
        cu.resolution_u = 24

        # Assign to settings
        s.terrain = terrain
        s.curve = curve

        # Setup
        bpy.ops.mototrack.setup_track()

        # Nice colors for visual clarity
        curve.show_in_front = True

        # Frame
        bpy.ops.object.select_all(action='DESELECT')
        terrain.select_set(True)
        context.view_layer.objects.active = terrain
        return {'FINISHED'}


class MT_OT_export_heightmap(Operator):
    bl_idname = "mototrack.export_heightmap"
    bl_label = "Export Heightmap (PNG)"
    bl_description = "Bake the baked terrain into a 16-bit grayscale heightmap"
    bl_options = {'REGISTER'}

    filepath: StringProperty(subtype='FILE_PATH', default="//mt_heightmap.png")
    resolution: IntProperty(name="Resolution", default=1024, min=64, max=8192)

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        import numpy as np
        s = context.scene.mototrack
        if s.terrain is None:
            self.report({'ERROR'}, "No terrain")
            return {'CANCELLED'}
        deps = context.evaluated_depsgraph_get()
        evl = s.terrain.evaluated_get(deps)
        mesh = bpy.data.meshes.new_from_object(evl, preserve_all_data_layers=False, depsgraph=deps)
        try:
            mw = s.terrain.matrix_world
            N = self.resolution
            arr = np.zeros((N, N), dtype=np.float32)
            # Bounding box
            xs = [(mw @ v.co).x for v in mesh.vertices]
            ys = [(mw @ v.co).y for v in mesh.vertices]
            zs = [(mw @ v.co).z for v in mesh.vertices]
            if not xs:
                self.report({'ERROR'}, "Empty terrain")
                return {'CANCELLED'}
            xmin, xmax = min(xs), max(xs)
            ymin, ymax = min(ys), max(ys)
            zmin, zmax = min(zs), max(zs)
            zrng = max(1e-6, zmax - zmin)
            # Rasterize via nearest per-vertex (approximate)
            counts = np.zeros_like(arr)
            for v in mesh.vertices:
                w = mw @ v.co
                i = int((w.x - xmin) / max(1e-6, xmax - xmin) * (N - 1))
                j = int((w.y - ymin) / max(1e-6, ymax - ymin) * (N - 1))
                arr[j, i] += (w.z - zmin) / zrng
                counts[j, i] += 1.0
            counts[counts == 0] = 1.0
            arr /= counts
            # Save as PNG via Blender's image API
            img = bpy.data.images.new("MT_Heightmap", width=N, height=N, alpha=False, float_buffer=False)
            flat = np.zeros((N * N, 4), dtype=np.float32)
            flat[:, 0] = arr.flatten()
            flat[:, 1] = arr.flatten()
            flat[:, 2] = arr.flatten()
            flat[:, 3] = 1.0
            img.pixels[:] = flat.flatten().tolist()
            img.filepath_raw = bpy.path.abspath(self.filepath)
            img.file_format = 'PNG'
            img.save()
            self.report({'INFO'}, f"Heightmap saved: {img.filepath_raw}")
            return {'FINISHED'}
        finally:
            bpy.data.meshes.remove(mesh)


class MT_OT_export_spline(Operator):
    bl_idname = "mototrack.export_spline"
    bl_label = "Export Spline (CSV)"
    bl_description = "Export evaluated spline points as CSV (x,y,z, u, tangent_x, tangent_y, tangent_z)"
    bl_options = {'REGISTER'}

    filepath: StringProperty(subtype='FILE_PATH', default="//mt_spline.csv")
    samples:  IntProperty(name="Samples", default=512, min=8, max=8192)

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        s = context.scene.mototrack
        if s.curve is None:
            self.report({'ERROR'}, "No curve")
            return {'CANCELLED'}
        c = s.curve.data.copy()
        tmp = bpy.data.objects.new("MT_TempCurve", c)
        context.scene.collection.objects.link(tmp)
        tmp.matrix_world = s.curve.matrix_world
        try:
            c.resolution_u = 64
            # Manual evaluation — 5.1-safe
            pts = _evaluate_curve_points(tmp, min_samples_per_segment=64)
            # Dummy mesh placeholder so the finally branch's bpy.data.meshes.remove works
            m = bpy.data.meshes.new("_mt_tmp_placeholder")
            # Project onto terrain z if present
            if s.terrain is not None:
                projected = []
                for p in pts:
                    hp = _raycast_terrain(s.terrain, p) or p
                    projected.append(hp)
                pts = projected
            # Resample to N points
            N = self.samples
            if len(pts) > 1 and N > 1:
                # cumulative arc length
                lens = [0.0]
                for i in range(1, len(pts)):
                    lens.append(lens[-1] + (pts[i] - pts[i - 1]).length)
                total = lens[-1] or 1.0
                out = []
                for i in range(N):
                    u = i / (N - 1)
                    s_target = u * total
                    # find segment
                    j = 1
                    while j < len(lens) and lens[j] < s_target:
                        j += 1
                    j = min(j, len(pts) - 1)
                    f = (s_target - lens[j - 1]) / max(1e-9, (lens[j] - lens[j - 1]))
                    p = pts[j - 1].lerp(pts[j], f)
                    # tangent
                    t = (pts[j] - pts[j - 1])
                    if t.length > 1e-9:
                        t.normalize()
                    out.append((p, t, u))
                with open(bpy.path.abspath(self.filepath), "w") as f:
                    f.write("x,y,z,u,tx,ty,tz\n")
                    for p, t, u in out:
                        f.write(f"{p.x:.6f},{p.y:.6f},{p.z:.6f},{u:.6f},{t.x:.6f},{t.y:.6f},{t.z:.6f}\n")
                self.report({'INFO'}, f"Spline saved: {self.filepath}")
            bpy.data.meshes.remove(m)
        finally:
            bpy.data.objects.remove(tmp, do_unlink=True)
            bpy.data.curves.remove(c)
        return {'FINISHED'}


class MT_OT_export_markers(Operator):
    bl_idname = "mototrack.export_markers"
    bl_label = "Export Markers (JSON)"
    bl_description = "Export berm and jump marker positions and parameters as JSON"
    bl_options = {'REGISTER'}

    filepath: StringProperty(subtype='FILE_PATH', default="//mt_markers.json")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        import json
        s = context.scene.mototrack
        data = {"berms": [], "jumps": []}
        if s.berm_collection:
            for o in s.berm_collection.objects:
                data["berms"].append({
                    "name": o.name,
                    "location": list(o.location),
                    "scale": list(o.scale),
                    "rotation_euler": list(o.rotation_euler),
                })
        if s.jump_collection:
            for o in s.jump_collection.objects:
                data["jumps"].append({
                    "name": o.name,
                    "location": list(o.location),
                    "scale": list(o.scale),
                    "rotation_euler": list(o.rotation_euler),
                })
        with open(bpy.path.abspath(self.filepath), "w") as f:
            json.dump(data, f, indent=2)
        self.report({'INFO'}, f"Markers saved: {self.filepath}")
        return {'FINISHED'}


class MT_OT_remove_markers(Operator):
    bl_idname = "mototrack.remove_markers"
    bl_label = "Clear Markers"
    bl_description = "Delete all MotoTrack berm + jump markers"
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(items=[
        ('BERMS', "Berms", ""),
        ('JUMPS', "Jumps", ""),
        ('BOTH', "Both", ""),
    ], default='BOTH')

    def execute(self, context):
        s = context.scene.mototrack
        targets = []
        if self.mode in {'BERMS','BOTH'} and s.berm_collection:
            targets.extend(list(s.berm_collection.objects))
        if self.mode in {'JUMPS','BOTH'} and s.jump_collection:
            targets.extend(list(s.jump_collection.objects))
        for o in targets:
            bpy.data.objects.remove(o, do_unlink=True)
        if s.terrain: s.terrain.update_tag()
        return {'FINISHED'}


# =============================================================================
# UI
# =============================================================================

def _mod_prop(layout, mod, sock_name):
    """Helper to draw a modifier input by its interface socket name."""
    ng = mod.node_group
    for it in ng.interface.items_tree:
        if it.item_type == 'SOCKET' and it.in_out == 'INPUT' and it.name == sock_name:
            layout.prop(mod, f'["{it.identifier}"]', text=sock_name)
            return
    layout.label(text=f"(missing {sock_name})", icon='ERROR')


def _get_mod(obj):
    if obj is None: return None
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group and m.node_group.name == NG_MASTER:
            return m
    return None


class MT_PT_main(Panel):
    bl_label = "MotoTrack"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"

    def draw(self, context):
        layout = self.layout
        s = context.scene.mototrack
        col = layout.column(align=True)
        col.prop(s, "terrain")
        col.prop(s, "curve")
        row = col.row(align=True)
        row.operator("mototrack.setup_track", icon='MOD_NODES')
        row.operator("mototrack.build_nodegroups", icon='FILE_REFRESH', text="")
        col.separator()
        col.operator("mototrack.setup_demo", icon='OUTLINER_OB_LIGHTPROBE')


class MT_PT_carve(Panel):
    bl_label = "Carve & Width"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        s = context.scene.mototrack
        mod = _get_mod(s.terrain)
        if mod is None:
            layout.label(text="Run Setup Track first.", icon='INFO')
            return
        for nm in ("Track Width", "Blend Width", "Carve Depth",
                   "Falloff Sharpness", "Flatten Strength",
                   "Height Offset", "Curve Samples", "Ray Distance"):
            _mod_prop(layout, mod, nm)


class MT_PT_banking(Panel):
    bl_label = "Banking"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        mod = _get_mod(context.scene.mototrack.terrain)
        if mod is None: return
        for nm in ("Banking Amount", "Banking Falloff"):
            _mod_prop(layout, mod, nm)


class MT_PT_berms(Panel):
    bl_label = "Berms"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        s = context.scene.mototrack
        layout.prop(s, "berm_collection")
        row = layout.row(align=True)
        row.operator("mototrack.add_berm", icon='ADD')
        op = row.operator("mototrack.remove_markers", text="Clear", icon='TRASH')
        op.mode = 'BERMS'
        mod = _get_mod(s.terrain)
        if mod is None: return
        for nm in ("Berm Height", "Berm Falloff", "Berm Threshold",
                   "Berm Sharpness", "Berm Lip", "Berm Side"):
            _mod_prop(layout, mod, nm)


def _active_jump_rig(context):
    """Return the active jump rig empty if the active object is one, else None."""
    obj = context.active_object
    if obj and obj.get("mt_is_jump_rig", False):
        return obj
    return None


class MT_PT_jumps(Panel):
    bl_label = "Jumps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        s = context.scene.mototrack

        # Collection + quick actions
        col = layout.column(align=True)
        col.prop(s, "jump_collection")
        row = col.row(align=True)
        row.operator("mototrack.add_jump", text="Add Jump", icon='ADD')
        row.operator("mototrack.add_whoops", text="Whoops", icon='FORCE_WIND')
        row.operator("mototrack.duplicate_jump", text="", icon='DUPLICATE')
        row.operator("mototrack.snap_jumps_to_terrain", text="", icon='SNAP_ON')
        op = row.operator("mototrack.remove_markers", text="", icon='TRASH')
        op.mode = 'JUMPS'

        layout.separator()

        # Preset gallery — 3 columns, big icon buttons
        box = layout.box()
        box.label(text="Preset Gallery", icon='PRESET')
        grid = box.grid_flow(columns=3, even_columns=True, even_rows=True, align=True)
        for key, (name, icon, scale, euler, desc) in JUMP_PRESETS.items():
            sub = grid.column(align=True)
            op = sub.operator("mototrack.apply_jump_preset", text=name, icon=icon)
            op.preset = key

        # Global shape settings — apply to all jumps at once
        layout.separator()
        mod = _get_mod(s.terrain)
        if mod is None:
            return
        box = layout.box()
        box.label(text="Profile Shape (all jumps)", icon='IPO_EASE_IN_OUT')
        col = box.column(align=True)
        for nm in ("Crest Width", "Lip Sharpness", "Pocket Depth",
                   "Hip Angle", "Taper Amount"):
            _mod_prop(col, mod, nm)

        box = layout.box()
        box.label(text="Fallback Defaults", icon='WORLD')
        box.label(text="Used when a jump's scale/rotation is 0.", icon='INFO')
        col = box.column(align=True)
        for nm in ("Jump Length", "Jump Height", "Face Steepness",
                   "Landing Steepness", "Width Taper"):
            _mod_prop(col, mod, nm)


class MT_PT_active_jump(Panel):
    bl_label = "Edit Active Jump"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_jumps"

    @classmethod
    def poll(cls, context):
        return _active_jump_rig(context) is not None

    def draw(self, context):
        layout = self.layout
        rig = _active_jump_rig(context)
        if rig is None:
            layout.label(text="Select a jump rig.", icon='INFO')
            return

        # Header — current preset type
        jt = rig.get("mt_jump_type", "CUSTOM")
        jt_name = JUMP_PRESETS.get(jt, ("Custom",))[0] if jt in JUMP_PRESETS else jt
        header = layout.row(align=True)
        header.label(text=f"{rig.name}", icon='EMPTY_ARROWS')
        header.label(text=f"[{jt_name}]")

        # Live size/shape sliders — these write directly to the rig's transform
        # and trigger modifier re-eval automatically.
        box = layout.box()
        col = box.column(align=True)
        col.label(text="Size", icon='FULLSCREEN_ENTER')
        row = col.row(align=True)
        row.prop(rig, "scale", index=0, text="Length (m)")
        row = col.row(align=True)
        row.prop(rig, "scale", index=2, text="Height (m)")
        row = col.row(align=True)
        row.prop(rig, "scale", index=1, text="Width ×")

        col = box.column(align=True)
        col.label(text="Shape", icon='IPO_EASE_IN_OUT')
        row = col.row(align=True)
        row.prop(rig, "rotation_euler", index=0, text="Face Steepness")
        row = col.row(align=True)
        row.prop(rig, "rotation_euler", index=1, text="Landing Steepness")
        row = col.row(align=True)
        row.prop(rig, "rotation_euler", index=2, text="Banking Tilt")

        col = box.column(align=True)
        col.label(text="Placement", icon='PIVOT_CURSOR')
        col.prop(rig, "location", text="Location")

        # Actions
        row = layout.row(align=True)
        row.operator("mototrack.duplicate_jump", icon='DUPLICATE', text="Duplicate")
        row.operator("object.delete", icon='TRASH', text="Delete")


class MT_PT_surface(Panel):
    bl_label = "Surface Detail"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        mod = _get_mod(context.scene.mototrack.terrain)
        if mod is None: return
        for nm in ("Rut Amount", "Braking Bump Amount", "Dirt Breakup",
                   "Roughness", "Noise Scale", "Surface Seed"):
            _mod_prop(layout, mod, nm)


class MT_PT_export(Panel):
    bl_label = "Bake & Export"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "MotoTrack"
    bl_parent_id = "MT_PT_main"

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.operator("mototrack.bake_track", icon='CHECKMARK')
        col.separator()
        col.operator("mototrack.export_heightmap", icon='IMAGE_DATA')
        col.operator("mototrack.export_spline", icon='OUTLINER_DATA_CURVE')
        col.operator("mototrack.export_markers", icon='OUTLINER_OB_EMPTY')
        col.separator()
        col.operator("mototrack.reset_params", icon='LOOP_BACK')


# =============================================================================
# Registration
# =============================================================================

_classes = (
    MotoTrackSettings,
    MT_OT_build_nodegroups,
    MT_OT_setup_track,
    MT_OT_reset_params,
    MT_OT_add_berm,
    MT_OT_add_jump,
    MT_OT_apply_jump_preset,
    MT_OT_add_whoops_series,
    MT_OT_duplicate_jump,
    MT_OT_snap_jumps_to_terrain,
    MT_OT_bake_track,
    MT_OT_setup_demo,
    MT_OT_export_heightmap,
    MT_OT_export_spline,
    MT_OT_export_markers,
    MT_OT_remove_markers,
    MT_PT_main,
    MT_PT_carve,
    MT_PT_banking,
    MT_PT_berms,
    MT_PT_jumps,
    MT_PT_active_jump,
    MT_PT_surface,
    MT_PT_export,
)


def register():
    for c in _classes:
        try:
            bpy.utils.register_class(c)
        except ValueError:
            bpy.utils.unregister_class(c)
            bpy.utils.register_class(c)
    bpy.types.Scene.mototrack = PointerProperty(type=MotoTrackSettings)
    # Build node groups immediately so the UI works out of the box
    build_all_node_groups()


def unregister():
    try:
        del bpy.types.Scene.mototrack
    except Exception:
        pass
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except Exception:
            pass


if __name__ == "__main__":
    register()
