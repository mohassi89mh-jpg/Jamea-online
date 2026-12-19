"""
Cyberpunk-night, animated version of the London Eye / Thames reference photo.

Run (headless):
    blender -b -P cyberpunk_london_eye.py                      # build + save .blend only
    blender -b -P cyberpunk_london_eye.py -- --render          # build + render PNG sequence
    blender -b -P cyberpunk_london_eye.py -- --render --mp4    # ... and assemble H.264 MP4
    blender -b -P cyberpunk_london_eye.py -- --frame 60        # render a single still
    blender -b -P cyberpunk_london_eye.py -- --preview         # 25 % res / low samples
Or paste into Blender's Text editor / bpy console and press Run (scene is built, nothing rendered).

Tested on Blender 5.3 (bpy module). Code paths for 4.2+ are included for the
API pieces that changed in 5.0 (compositor tree, animation channelbags, VSE strips).
"""
import bpy, os, sys, math, random
from mathutils import Vector

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
try:
    BASE = os.path.dirname(os.path.abspath(__file__))
except NameError:                                   # pasted into the Text editor
    BASE = bpy.path.abspath("//") or os.getcwd()

PHOTO_PATH   = os.path.join(BASE, "reference", "london_eye.jpg")       # the reference photo
FG_MASK_PATH = os.path.join(BASE, "reference", "london_eye_fg_alpha.png")  # OPTIONAL man/railing alpha matte
DEPTH_PATH   = os.path.join(BASE, "reference", "london_eye_depth.png")     # OPTIONAL (reported only, not used)
BLEND_PATH   = os.path.join(BASE, "cyberpunk_london_eye.blend")
OUT_DIR_REL  = "//render_cyberpunk/"

RES_X, RES_Y = 1080, 1920            # portrait. Use 1920 x 1080 for landscape.
FPS, F_START, F_END = 24, 1, 150
SAMPLES = 96

# Cycles' shadow catcher only composites against the *world*, not against other geometry. Because the photo is a
# geometry plane, enabling it blanks the pavement. Turn it on only if you render with Film > Transparent and
# Alpha-Over onto the plate in the compositor.
SHADOW_CATCHER = False

CAM_Z        = 1.6                   # camera height (m)
LENS         = 35.0
HORIZON_V    = 0.385                 # where the far river bank sits in the frame (0 = top, 1 = bottom)
PHOTO_DIST   = 80.0                  # distance of the projection plane
PHOTO_MARGIN = 1.15                  # plane oversize so the push-in / handheld never shows edges
FG_DIST      = 3.5                   # distance of the optional foreground-matte plane (the man)
PUSH_IN_M    = 1.8                   # metres of dolly over the clip

# reference photo is 1320 x 2538 px; landmarks in photo pixels
IMG_W, IMG_H = 1320, 2538
HORIZON_PY   = 977                   # far bank y in photo px
EYE_CENTER   = (289, 660)            # London Eye hub (px)
EYE_RADIUS_V = 330                   # vertical radius of wheel (px)
EYE_RADIUS_H = 188                   # horizontal radius -> wheel is seen obliquely
EYE_DEPTH    = 70.0

DENSITY_RANGE = (0.002, 0.008)       # volume density driven by noise (mean ~0.005)

random.seed(7)
TAU = math.tau


# ----------------------------------------------------------------------------
# HELPERS
# ----------------------------------------------------------------------------
def log(*a):
    print("[cyberpunk]", *a)


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    return bpy.context.scene


def collection(name):
    c = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(c)
    return c


def link(obj, coll):
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    coll.objects.link(obj)
    return obj


def new_empty(name, loc=(0, 0, 0), rot=(0, 0, 0), coll=None, display="PLAIN_AXES", size=1.0):
    o = bpy.data.objects.new(name, None)
    o.empty_display_type = display
    o.empty_display_size = size
    o.location, o.rotation_euler = loc, rot
    (coll or bpy.context.scene.collection).objects.link(o)
    return o


def mesh_op(op, name, coll, **kw):
    op(**kw)
    o = bpy.context.active_object
    o.name = name
    link(o, coll)
    return o


def fcurves_of(idblock):
    """F-curves of an ID, for both legacy actions (<=4.3) and layered actions (>=4.4/5.x)."""
    ad = idblock.animation_data
    if not ad or not ad.action:
        return []
    act = ad.action
    if hasattr(act, "fcurves"):
        return list(act.fcurves)
    from bpy_extras import anim_utils
    cb = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
    return list(cb.fcurves) if cb else []


def linearize(idblock, extrapolate=True):
    for fc in fcurves_of(idblock):
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"
        if extrapolate:
            fc.extrapolation = "LINEAR"


def animate_socket(sock, node_tree, f0, v0, f1, v1):
    sock.default_value = v0
    sock.keyframe_insert("default_value", frame=f0)
    sock.default_value = v1
    sock.keyframe_insert("default_value", frame=f1)
    linearize(node_tree)


def add_noise_mod(fc, scale, strength, phase=0.0, depth=1):
    m = fc.modifiers.new("NOISE")
    m.scale, m.strength, m.phase, m.depth = scale, strength, phase, depth
    return m


# --- materials --------------------------------------------------------------
def new_mat(name):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    return m, nt


def neon_mat(name, color, strength=8.0):
    m, nt = new_mat(name)
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1)
    em.inputs["Strength"].default_value = strength
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return m


def hexrgb(h):
    h = h.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple(((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92 for c in srgb)


CYAN, MAGENTA, VIOLET, AMBER = hexrgb("#19e6ff"), hexrgb("#ff2bd6"), hexrgb("#7a4dff"), hexrgb("#ffb347")


# --- projection maths -------------------------------------------------------
def frame_height_at(d):
    return d * 36.0 / LENS          # sensor fit AUTO -> 36 mm applies to the longer (vertical) side


def photo_plane_dims(d, margin=PHOTO_MARGIN):
    fw = frame_height_at(d) * RES_X / RES_Y
    w = fw * margin
    return w, w * IMG_H / IMG_W


def photo_plane_center_z(d, h):
    # place the plane so the far-bank horizon px sits exactly at camera height
    return CAM_Z - (0.5 - HORIZON_PY / IMG_H) * h


def px_to_world(px, py, depth):
    """Photo pixel -> world position, as seen from the start camera, pushed to `depth`."""
    w, h = photo_plane_dims(PHOTO_DIST)
    zc = photo_plane_center_z(PHOTO_DIST, h)
    x = (px / IMG_W - 0.5) * w
    z = zc + (0.5 - py / IMG_H) * h
    k = depth / PHOTO_DIST
    return Vector((x * k, depth, CAM_Z + (z - CAM_Z) * k))


def px_len_to_world(npx, depth):
    _, h = photo_plane_dims(PHOTO_DIST)
    return npx / IMG_H * h * depth / PHOTO_DIST


# ----------------------------------------------------------------------------
# 0. SCENE / RENDER SETTINGS
# ----------------------------------------------------------------------------
def setup_render(scene):
    scene.render.engine = "CYCLES"
    r = scene.render
    r.resolution_x, r.resolution_y, r.resolution_percentage = RES_X, RES_Y, 100
    r.fps = FPS
    scene.frame_start, scene.frame_end = F_START, F_END
    cy = scene.cycles
    cy.samples = SAMPLES
    cy.use_denoising = True
    cy.max_bounces, cy.transparent_max_bounces, cy.volume_bounces = 8, 24, 2
    cy.volume_step_rate = 1.5
    try:
        scene.render.motion_blur_position = "CENTER"
    except Exception:
        cy.motion_blur_position = "CENTER"
    r.use_motion_blur = True                  # streak blur for rain + wheel
    r.motion_blur_shutter = 0.6
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = dev
                prefs.get_devices()
                if any(d.type != "CPU" for d in prefs.devices):
                    for d in prefs.devices:
                        d.use = True
                    cy.device = "GPU"
                    break
            except Exception:
                continue
    except Exception:
        pass
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.display_settings.display_device = "sRGB"


# ----------------------------------------------------------------------------
# 1. CAMERA + PROJECTION
# ----------------------------------------------------------------------------
def load_image(path, name, colorspace="sRGB"):
    if os.path.exists(path):
        img = bpy.data.images.load(path)
    else:
        import numpy as np
        img = bpy.data.images.new(name, IMG_W, IMG_H)
        yy = np.linspace(1, 0, IMG_H)[:, None]
        px = np.ones((IMG_H, IMG_W, 4), dtype=np.float32)
        px[..., 0] = 0.25 + 0.2 * yy
        px[..., 1] = 0.28 + 0.2 * yy
        px[..., 2] = 0.35 + 0.2 * yy
        img.pixels.foreach_set(px.ravel())
        img.pack()
        log("MISSING:", path, "-> placeholder gradient generated")
    img.name = name
    img.colorspace_settings.name = colorspace
    return img


def night_photo_material(name, img, mask_img=None):
    """Photo graded to night. Emissive base + diffuse part so cyan/magenta lights relight it."""
    m, nt = new_mat(name)
    N, L = nt.nodes, nt.links
    tex = N.new("ShaderNodeTexImage"); tex.image = img; tex.extension = "CLIP"
    hsv = N.new("ShaderNodeHueSaturation")
    hsv.inputs["Saturation"].default_value = 0.55
    hsv.inputs["Value"].default_value = 0.55
    gam = N.new("ShaderNodeGamma"); gam.inputs["Gamma"].default_value = 1.9      # deepen mid-tones
    tint = N.new("ShaderNodeMix"); tint.data_type = "RGBA"; tint.blend_type = "MULTIPLY"
    tint.inputs["Factor"].default_value = 1.0
    tint.inputs["B"].default_value = (0.36, 0.48, 1.0, 1.0)                        # cool blue / violet
    em = N.new("ShaderNodeEmission"); em.inputs["Strength"].default_value = 1.0
    df = N.new("ShaderNodeBsdfDiffuse")
    add = N.new("ShaderNodeAddShader")
    out = N.new("ShaderNodeOutputMaterial")
    L.new(tex.outputs["Color"], hsv.inputs["Color"])
    L.new(hsv.outputs[0], gam.inputs["Color"])
    L.new(gam.outputs[0], tint.inputs["A"])
    L.new(tint.outputs["Result"], em.inputs["Color"])
    L.new(tint.outputs["Result"], df.inputs["Color"])
    L.new(em.outputs[0], add.inputs[0]); L.new(df.outputs[0], add.inputs[1])
    last = add.outputs[0]
    if mask_img is not None:
        mt = N.new("ShaderNodeTexImage"); mt.image = mask_img; mt.extension = "CLIP"
        mask_img.colorspace_settings.name = "Non-Color"
        tr = N.new("ShaderNodeBsdfTransparent")
        mx = N.new("ShaderNodeMixShader")
        L.new(mt.outputs["Color"], mx.inputs["Fac"])
        L.new(tr.outputs[0], mx.inputs[1]); L.new(last, mx.inputs[2])
        last = mx.outputs[0]
    L.new(last, out.inputs["Surface"])
    return m


def image_plane(name, depth, material, coll, zc=None):
    w, h = photo_plane_dims(depth)
    o = mesh_op(bpy.ops.mesh.primitive_plane_add, name, coll, size=1,
                location=(0, depth, zc if zc is not None else photo_plane_center_z(depth, h)),
                rotation=(math.pi / 2, 0, 0))
    o.scale = (w, h, 1)
    o.data.materials.append(material)
    o.visible_shadow = False
    return o


def build_camera_and_projection(scene, coll):
    cam_data = bpy.data.cameras.new("CyberCam")
    cam_data.lens = LENS
    cam_data.clip_end = 2000
    cam_data.sensor_fit = "AUTO"
    cam_data.shift_y = -(0.5 - HORIZON_V)              # horizon sits at HORIZON_V
    cam = bpy.data.objects.new("CyberCam", cam_data)
    cam.location = (0, 0, CAM_Z)
    cam.rotation_euler = (math.pi / 2, 0, 0)
    coll.objects.link(cam)
    scene.camera = cam

    # background projection plane (reference photo)
    photo = load_image(PHOTO_PATH, "ref_photo")
    image_plane("PhotoProjection_BG", PHOTO_DIST, night_photo_material("MAT_NightPhoto", photo), coll)

    # optional foreground matte plane (man + railing in front of the neon) -- only if an alpha matte exists
    if os.path.exists(FG_MASK_PATH):
        mask = load_image(FG_MASK_PATH, "ref_fg_alpha", "Non-Color")
        fg_photo = load_image(PHOTO_PATH, "ref_photo_fg")
        _, h = photo_plane_dims(PHOTO_DIST)
        zc = CAM_Z + (photo_plane_center_z(PHOTO_DIST, h) - CAM_Z) * FG_DIST / PHOTO_DIST
        image_plane("PhotoProjection_FG_Man", FG_DIST, night_photo_material("MAT_NightPhoto_FG", fg_photo, mask), coll, zc)
    else:
        log("MISSING:", FG_MASK_PATH, "(no foreground matte -> wheel/rain/fog are not occluded by the man)")

    # ground (shadow catcher) = pavement under the camera, ends at the railing
    ground = mesh_op(bpy.ops.mesh.primitive_plane_add, "Ground_ShadowCatcher", coll,
                     size=1, location=(0, 1.0, 0.0))
    ground.scale = (40, 11.0, 1)          # y from -4.5 .. 6.5  (rail line ~ y 4.5-6)
    ground.is_shadow_catcher = SHADOW_CATCHER
    if not SHADOW_CATCHER:                 # invisible light-receiver so the photo's pavement stays visible
        gm, gnt = new_mat("MAT_Ground_Invisible")
        tr = gnt.nodes.new("ShaderNodeBsdfTransparent"); go = gnt.nodes.new("ShaderNodeOutputMaterial")
        gnt.links.new(tr.outputs[0], go.inputs["Surface"])
        ground.data.materials.append(gm)
    return cam


# ----------------------------------------------------------------------------
# 2. WORLD, VOLUME, LIGHTS
# ----------------------------------------------------------------------------
def build_world(scene):
    w = bpy.data.worlds.new("NightWorld")
    scene.world = w
    w.use_nodes = True
    nt = w.node_tree; nt.nodes.clear()
    sky = nt.nodes.new("ShaderNodeTexSky")
    try:
        sky.sky_type = "NISHITA"
    except TypeError:                                   # 5.x renamed the Nishita model
        sky.sky_type = "MULTIPLE_SCATTERING"
    sky.sun_elevation = math.radians(-14)           # below horizon: deep twilight blue
    sky.sun_rotation = math.radians(200)
    sky.air_density = 1.0
    if hasattr(sky, "aerosol_density"):
        sky.aerosol_density = 3.0
    elif hasattr(sky, "dust_density"):
        sky.dust_density = 3.0
    tint = nt.nodes.new("ShaderNodeMix"); tint.data_type = "RGBA"; tint.blend_type = "MULTIPLY"
    tint.inputs["Factor"].default_value = 1.0
    tint.inputs["B"].default_value = (0.35, 0.30, 1.0, 1.0)      # violet
    bg = nt.nodes.new("ShaderNodeBackground"); bg.inputs["Strength"].default_value = 0.35
    out = nt.nodes.new("ShaderNodeOutputWorld")
    nt.links.new(sky.outputs[0], tint.inputs["A"])
    nt.links.new(tint.outputs["Result"], bg.inputs["Color"])
    nt.links.new(bg.outputs[0], out.inputs["Surface"])


def build_volume(coll):
    o = mesh_op(bpy.ops.mesh.primitive_cube_add, "Atmosphere_VolumeDomain", coll, size=2,
                location=(0, 40, 14))
    o.scale = (70, 60, 18)                      # x +-70, y -20..100, z -4..32  (camera + photo plane inside)
    o.display_type = "WIRE"
    o.visible_shadow = False
    m, nt = new_mat("MAT_Atmosphere")
    N, L = nt.nodes, nt.links
    pv = N.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (0.45, 0.55, 1.0, 1)
    pv.inputs["Anisotropy"].default_value = 0.35
    pv.inputs["Density"].default_value = sum(DENSITY_RANGE) / 2
    noise = N.new("ShaderNodeTexNoise"); noise.noise_dimensions = "3D"
    noise.inputs["Scale"].default_value = 0.12; noise.inputs["Detail"].default_value = 2.0
    mr = N.new("ShaderNodeMapRange")
    mr.inputs["To Min"].default_value, mr.inputs["To Max"].default_value = DENSITY_RANGE
    out = N.new("ShaderNodeOutputMaterial")
    L.new(noise.outputs["Fac"], mr.inputs["Value"])
    L.new(mr.outputs["Result"], pv.inputs["Density"])
    L.new(pv.outputs[0], out.inputs["Volume"])
    o.data.materials.append(m)
    return o


def build_lights(coll):
    tgt_rail = new_empty("Light_Target_Railing", (0.5, 4.2, 1.0), coll=coll, size=0.3)
    tgt_far = new_empty("Light_Target_Photo", (0, PHOTO_DIST, CAM_Z), coll=coll, size=0.5)

    def aim(obj, target):
        c = obj.constraints.new("TRACK_TO")
        c.target = target; c.track_axis = "TRACK_NEGATIVE_Z"; c.up_axis = "UP_Y"

    def light(name, kind, color, energy, loc, target, **kw):
        d = bpy.data.lights.new(name, kind)
        d.color, d.energy = color, energy
        for k, v in kw.items():
            setattr(d, k, v)
        o = bpy.data.objects.new(name, d)
        o.location = loc
        coll.objects.link(o)
        aim(o, target)
        return o

    # volumetric accent / rim spots aimed at the railing + foreground
    light("Rim_Cyan_Spot", "SPOT", CYAN, 3500, (-3.6, -1.5, 2.6), tgt_rail,
          spot_size=math.radians(48), spot_blend=0.9, shadow_soft_size=0.4)
    light("Rim_Magenta_Spot", "SPOT", MAGENTA, 2800, (3.8, -1.0, 2.9), tgt_rail,
          spot_size=math.radians(48), spot_blend=0.9, shadow_soft_size=0.4)
    # very low suns: the cool relight of the photo plane (diffuse part of the night material)
    light("Fill_Cyan_Sun", "SUN", CYAN, 0.35, (-30, -40, 20), tgt_far, angle=math.radians(8))
    light("Fill_Magenta_Sun", "SUN", MAGENTA, 0.22, (35, -40, 15), tgt_far, angle=math.radians(8))


# ----------------------------------------------------------------------------
# 3. NEON LONDON EYE RIG + HOLOGRAM SIGNS
# ----------------------------------------------------------------------------
def build_neon_wheel(coll):
    centre = px_to_world(*EYE_CENTER, EYE_DEPTH)
    R = px_len_to_world(EYE_RADIUS_V, EYE_DEPTH)
    tilt_deg = math.degrees(math.acos(EYE_RADIUS_H / EYE_RADIUS_V))          # ellipse -> oblique view
    tilt = new_empty("NeonWheel_Tilt", centre, (0, 0, math.radians(tilt_deg)), coll, "ARROWS", R * 0.2)
    rig = new_empty("NeonWheel_Rig", (0, 0, 0), (0, 0, 0), coll, "CIRCLE", R)
    rig.parent = tilt
    counter = new_empty("NeonWheel_CounterRig", (0, 0, 0), (0, 0, 0), coll, "CIRCLE", R * 1.2)
    counter.parent = tilt

    m_cyan = neon_mat("NEON_Cyan", CYAN, 14)
    m_mag = neon_mat("NEON_Magenta", MAGENTA, 10)
    m_vio = neon_mat("NEON_Violet", VIOLET, 6)
    m_amb = neon_mat("NEON_Amber", AMBER, 12)

    def finish(o, mat, parent):
        o.data.materials.append(mat)
        o.parent = parent
        o.visible_shadow = False
        return o

    # outer + inner rim rings (wheel lies in local XZ plane, axis = local Y)
    finish(mesh_op(bpy.ops.mesh.primitive_torus_add, "Eye_RimOuter", coll, major_radius=R, minor_radius=R * 0.011,
                   major_segments=160, minor_segments=8, rotation=(math.pi / 2, 0, 0)), m_cyan, rig)
    finish(mesh_op(bpy.ops.mesh.primitive_torus_add, "Eye_RimInner", coll, major_radius=R * 0.94, minor_radius=R * 0.006,
                   major_segments=160, minor_segments=8, rotation=(math.pi / 2, 0, 0)), m_mag, rig)
    finish(mesh_op(bpy.ops.mesh.primitive_uv_sphere_add, "Eye_Hub", coll, radius=R * 0.05, location=(0, 0, 0),
                   segments=24, ring_count=12), m_amb, rig)
    # spokes + capsule pods
    n_spokes, n_pods = 32, 32
    for i in range(n_spokes):
        a = TAU * i / n_spokes
        d = Vector((math.sin(a), 0, math.cos(a)))
        L_ = R * 0.94
        finish(mesh_op(bpy.ops.mesh.primitive_cylinder_add, f"Eye_Spoke_{i:02d}", coll, radius=R * 0.0022,
                       depth=L_, vertices=6, location=d * L_ / 2, rotation=(0, a, 0)), m_vio, rig)
    for i in range(n_pods):
        a = TAU * (i + 0.5) / n_pods
        d = Vector((math.sin(a), 0, math.cos(a)))
        pod = finish(mesh_op(bpy.ops.mesh.primitive_uv_sphere_add, f"Eye_Pod_{i:02d}", coll, radius=R * 0.03,
                             location=d * R * 1.035, segments=12, ring_count=6), m_amb if i % 4 == 0 else m_cyan, rig)
        pod.scale = (1, 0.8, 1.5)
        pod.rotation_euler = (0, a, 0)
    # A-frame support legs (static, glow)
    for sx in (1, -1):
        o = mesh_op(bpy.ops.mesh.primitive_cylinder_add, "Eye_Leg", coll, radius=R * 0.008, depth=R * 1.15,
                    vertices=6, location=(sx * R * 0.14, 0, -R * 0.55), rotation=(0, sx * math.radians(14), 0))
        finish(o, m_cyan, tilt)

    # decorative counter-rotating neon arcs echoing the silhouette
    for k, (rad, span, mat, ofs) in enumerate([(1.12, 200, m_mag, 20), (1.22, 120, m_cyan, 200), (1.30, 70, m_amb, 90)]):
        cu = bpy.data.curves.new(f"Eye_Arc_{k}", "CURVE")
        cu.dimensions = "3D"; cu.bevel_depth = R * 0.006; cu.bevel_resolution = 3
        sp = cu.splines.new("POLY")
        pts = 64
        sp.points.add(pts - 1)
        for j in range(pts):
            a = math.radians(ofs + span * j / (pts - 1))
            sp.points[j].co = (math.sin(a) * R * rad, 0, math.cos(a) * R * rad, 1)
        o = bpy.data.objects.new(f"Eye_Arc_{k}", cu)
        coll.objects.link(o)
        finish(o, mat, counter)

    # slow continuous rotation (linear, extrapolated -> never stops)
    for obj, deg in ((rig, 45.0), (counter, -70.0)):
        obj.rotation_euler.y = 0.0
        obj.keyframe_insert("rotation_euler", index=1, frame=F_START)
        obj.rotation_euler.y = math.radians(deg)
        obj.keyframe_insert("rotation_euler", index=1, frame=F_END)
        linearize(obj)
    return rig


def make_sign_texture(name, color, seed, w=256, h=512):
    import numpy as np
    rng = random.Random(seed)
    px = np.zeros((h, w, 4), dtype=np.float32)
    col = np.array([*color, 1.0], dtype=np.float32)

    def rect(x0, y0, x1, y1, a=1.0):
        px[y0:y1, x0:x1, :3] = col[:3]
        px[y0:y1, x0:x1, 3] = np.maximum(px[y0:y1, x0:x1, 3], a)

    t = 6
    rect(4, 4, w - 4, 4 + t); rect(4, h - 4 - t, w - 4, h - 4)          # frame
    rect(4, 4, 4 + t, h - 4); rect(w - 4 - t, 4, w - 4, h - 4)
    y = 40
    while y < h - 60:                                                   # glyph-like text lines
        bar_h = rng.choice((14, 22, 40, 70))
        x = 24
        while x < w - 30:
            gw = rng.randint(10, 46)
            if rng.random() > 0.25:
                rect(x, y, min(x + gw, w - 24), y + bar_h, 0.95)
            x += gw + rng.randint(6, 14)
        y += bar_h + rng.randint(14, 30)
    # scanlines
    px[::4, :, 3] *= 0.55
    img = bpy.data.images.new(name, w, h, alpha=True)
    img.pixels.foreach_set(px.ravel())
    img.pack()
    return img


def build_signs(coll):
    specs = [  # name, photo-px position, depth, height px, rot z (deg), colour, seed, base strength
        ("Holo_Sign_A", (1040, 760), 55.0, 330, -28, MAGENTA, 1, 7.0),
        ("Holo_Sign_B", (700, 560), 62.0, 300, 18, CYAN, 2, 6.0),
        ("Holo_Sign_C", (70, 1000), 48.0, 290, 32, AMBER, 3, 6.5),
    ]
    out = []
    for name, (px, py), depth, hpx, rz, col, seed, strength in specs:
        img = make_sign_texture(f"{name}_tex", col, seed)
        hh = px_len_to_world(hpx, depth)
        o = mesh_op(bpy.ops.mesh.primitive_plane_add, name, coll, size=1, location=px_to_world(px, py, depth),
                    rotation=(math.pi / 2, 0, math.radians(rz)))
        o.scale = (hh * 0.5, hh, 1)
        o.visible_shadow = False
        m, nt = new_mat(f"MAT_{name}")
        N, L = nt.nodes, nt.links
        tex = N.new("ShaderNodeTexImage"); tex.image = img; tex.extension = "CLIP"
        em = N.new("ShaderNodeEmission")
        tr = N.new("ShaderNodeBsdfTransparent")
        mx = N.new("ShaderNodeMixShader")
        outn = N.new("ShaderNodeOutputMaterial")
        L.new(tex.outputs["Color"], em.inputs["Color"])
        L.new(tex.outputs["Alpha"], mx.inputs["Fac"])
        L.new(tr.outputs[0], mx.inputs[1]); L.new(em.outputs[0], mx.inputs[2])
        L.new(mx.outputs[0], outn.inputs["Surface"])
        try:
            m.surface_render_method = "BLENDED"
        except Exception:
            pass
        o.data.materials.append(m)
        # flicker: keyframe strength, then add Noise modifiers on the F-curve
        s = em.inputs["Strength"]
        s.default_value = strength
        s.keyframe_insert("default_value", frame=F_START)
        s.keyframe_insert("default_value", frame=F_END)
        for fc in fcurves_of(nt):
            add_noise_mod(fc, scale=5.0, strength=strength * 0.9, phase=seed * 13.0, depth=1)
            add_noise_mod(fc, scale=1.4, strength=strength * 0.5, phase=seed * 5.0, depth=0)
        out.append(o)
    return out


# ----------------------------------------------------------------------------
# 4. RAIN + WET WATER
# ----------------------------------------------------------------------------
def build_rain(scene, coll):
    # streak instance (long axis = X so "velocity" rotation lines it up with the fall direction)
    streak = mesh_op(bpy.ops.mesh.primitive_cylinder_add, "RainStreak_Instance", coll,
                     radius=0.0045, depth=0.9, vertices=6, location=(0, -50, -50))
    m, nt = new_mat("MAT_Rain")
    em = nt.nodes.new("ShaderNodeEmission"); em.inputs["Color"].default_value = (0.7, 0.85, 1.0, 1); em.inputs["Strength"].default_value = 3.0
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    mx = nt.nodes.new("ShaderNodeMixShader"); mx.inputs["Fac"].default_value = 0.45
    o = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tr.outputs[0], mx.inputs[1]); nt.links.new(em.outputs[0], mx.inputs[2]); nt.links.new(mx.outputs[0], o.inputs[0])
    streak.data.materials.append(m)
    streak.visible_shadow = False

    emitter = mesh_op(bpy.ops.mesh.primitive_plane_add, "RainEmitter", coll, size=1, location=(0, 12, 10))
    emitter.scale = (26, 46, 1)
    bpy.ops.object.select_all(action="DESELECT")
    emitter.select_set(True); bpy.context.view_layer.objects.active = emitter
    bpy.ops.object.particle_system_add()
    ps_mod = emitter.particle_systems[0]; ps_mod.name = "Rain"
    ps = ps_mod.settings
    ps.name = "RainSettings"
    ps.type = "EMITTER"
    ps.count = 42000
    ps.frame_start, ps.frame_end = -30, F_END          # pre-roll so rain already falls on frame 1
    ps.lifetime, ps.lifetime_random = 40, 0.1
    ps.emit_from = "FACE"; ps.use_emit_random = True
    ps.normal_factor = -7.0                             # shoot downward from the up-facing plane
    ps.object_align_factor = (1.2, 0.0, 0.0)            # slight wind slant
    ps.factor_random = 1.0
    ps.physics_type = "NEWTON"; ps.mass = 0.2
    ps.effector_weights.gravity = 1.0
    ps.render_type = "OBJECT"; ps.instance_object = streak
    ps.particle_size = 1.0; ps.size_random = 0.45
    ps.use_rotations = False                           # streak is modelled vertical (long axis Z)
    emitter.show_instancer_for_render = False           # hide the plane itself, keep the rain
    emitter.show_instancer_for_viewport = False
    ps.display_percentage = 15
    return emitter


def build_water(coll):
    o = mesh_op(bpy.ops.mesh.primitive_plane_add, "River_WetReflection", coll, size=1, location=(0, 160, -0.6))
    o.scale = (400, 310, 1)                             # y 5 .. 315 : the river between railing and far bank
    o.visible_shadow = False
    m, nt = new_mat("MAT_RiverWet")
    N, L = nt.nodes, nt.links
    tc = N.new("ShaderNodeTexCoord")
    mp = N.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (1, 5.5, 1)      # stretch ripples along depth
    noise = N.new("ShaderNodeTexNoise"); noise.noise_dimensions = "4D"
    noise.inputs["Scale"].default_value = 1.1; noise.inputs["Detail"].default_value = 5; noise.inputs["Roughness"].default_value = 0.6
    wave = N.new("ShaderNodeTexWave"); wave.wave_type = "BANDS"; wave.bands_direction = "Y"
    wave.inputs["Scale"].default_value = 0.35; wave.inputs["Distortion"].default_value = 8.0
    wave.inputs["Detail"].default_value = 2.0
    wsum = N.new("ShaderNodeMath"); wsum.operation = "ADD"
    bump = N.new("ShaderNodeBump"); bump.inputs["Strength"].default_value = 0.65; bump.inputs["Distance"].default_value = 0.4
    ramp = N.new("ShaderNodeValToRGB")                                              # roughness variation
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[1].position = 0.30, 0.75
    ramp.color_ramp.elements[0].color = (0.04, 0.04, 0.04, 1); ramp.color_ramp.elements[1].color = (0.30, 0.30, 0.30, 1)
    bsdf = N.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.006, 0.012, 0.03, 1)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["IOR"].default_value = 1.33
    tr = N.new("ShaderNodeBsdfTransparent")
    mx = N.new("ShaderNodeMixShader"); mx.inputs["Fac"].default_value = 0.62 if os.path.exists(FG_MASK_PATH) else 0.40   # without a matte the water would also mirror/cover the man
    out = N.new("ShaderNodeOutputMaterial")
    L.new(tc.outputs["Object"], mp.inputs["Vector"])
    L.new(mp.outputs[0], noise.inputs["Vector"]); L.new(mp.outputs[0], wave.inputs["Vector"])
    L.new(noise.outputs["Fac"], wsum.inputs[0]); L.new(wave.outputs["Fac"], wsum.inputs[1])
    L.new(wsum.outputs[0], bump.inputs["Height"])
    L.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    L.new(ramp.outputs["Color"], bsdf.inputs["Roughness"])
    L.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    L.new(tr.outputs[0], mx.inputs[1]); L.new(bsdf.outputs[0], mx.inputs[2])
    L.new(mx.outputs[0], out.inputs["Surface"])
    o.data.materials.append(m)
    # animate: noise W + wave phase drift -> shimmering reflections
    animate_socket(noise.inputs["W"], nt, F_START, 0.0, F_END, 6.0)
    animate_socket(wave.inputs["Phase Offset"], nt, F_START, 0.0, F_END, 18.0)
    return o


# ----------------------------------------------------------------------------
# 5. CAMERA ANIMATION + COMPOSITOR + OUTPUT
# ----------------------------------------------------------------------------
def animate_camera(cam):
    cam.location = (0, 0, CAM_Z)
    cam.keyframe_insert("location", frame=F_START)
    cam.location = (0, PUSH_IN_M, CAM_Z)
    cam.keyframe_insert("location", frame=F_END)
    cam.rotation_euler = (math.pi / 2, 0, 0)
    cam.keyframe_insert("rotation_euler", frame=F_START)
    cam.keyframe_insert("rotation_euler", frame=F_END)
    for fc in fcurves_of(cam):
        if fc.data_path == "rotation_euler":                           # very slight handheld
            amp = {0: 0.0035, 1: 0.0025, 2: 0.0040}[fc.array_index]
            add_noise_mod(fc, 22.0, amp, phase=fc.array_index * 11.0, depth=1)
            add_noise_mod(fc, 7.0, amp * 0.35, phase=fc.array_index * 5.0, depth=0)
        elif fc.data_path == "location" and fc.array_index in (0, 2):
            add_noise_mod(fc, 26.0, 0.012, phase=fc.array_index * 7.0, depth=0)


def set_socket(node, name, value):
    try:
        node.inputs[name].default_value = value
        return True
    except Exception:
        return False


def build_compositor(scene):
    new_api = hasattr(scene, "compositing_node_group")
    if new_api:                                           # Blender 5.x
        tree = bpy.data.node_groups.new("CyberpunkComp", "CompositorNodeTree")
        tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        scene.compositing_node_group = tree
        out = tree.nodes.new("NodeGroupOutput")
    else:                                                 # 4.x
        scene.use_nodes = True
        tree = scene.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("CompositorNodeComposite")
    N, L = tree.nodes, tree.links
    rl = N.new("CompositorNodeRLayers")

    # --- neon bloom: Glare / Fog Glow ---------------------------------------
    gl = N.new("CompositorNodeGlare")
    if hasattr(gl, "glare_type"):                         # <= 4.x
        gl.glare_type = "FOG_GLOW"; gl.quality = "HIGH"; gl.threshold = 0.9; gl.size = 8; gl.mix = 0.0
    else:                                                 # 5.x: sockets
        for k, v in (("Type", "Fog Glow"), ("Quality", "High"), ("Threshold", 0.9), ("Smoothness", 0.5),
                     ("Strength", 0.9), ("Saturation", 1.0), ("Size", 0.65)):
            try:
                gl.inputs[k].default_value = v
            except Exception as e:
                log("glare socket", k, "->", e)
    # --- colour balance: cool shadows, subtle neon highlights ---------------
    cb = N.new("CompositorNodeColorBalance")
    lift, gamma, gain = (0.90, 0.95, 1.12, 1), (0.96, 1.0, 1.06, 1), (1.10, 0.97, 1.14, 1)
    if hasattr(cb, "correction_method"):
        cb.correction_method = "LIFT_GAMMA_GAIN"; cb.lift, cb.gamma, cb.gain = lift[:3], gamma[:3], gain[:3]
    else:
        for k, v in (("Type", "Lift/Gamma/Gain"), ("Lift", lift), ("Gamma", gamma), ("Gain", gain)):
            for sk in cb.inputs:                           # 5.x has two sockets per name (float / colour)
                if sk.name != k:
                    continue
                try:
                    sk.default_value = v
                except Exception:
                    pass

    L.new(rl.outputs["Image"], gl.inputs["Image"])
    L.new(gl.outputs[0], cb.inputs["Image"])
    L.new(cb.outputs[0], out.inputs[0])
    return tree


def setup_output(scene):
    r = scene.render
    r.filepath = OUT_DIR_REL + "frame_"
    try:
        r.image_settings.media_type = "IMAGE"
    except Exception:
        pass
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGB"
    r.image_settings.color_depth = "16"
    r.image_settings.compression = 15
    r.use_file_extension = True


def assemble_mp4():
    """Turn the PNG sequence into an H.264 MP4 using the Video Sequencer."""
    import glob
    out_dir = bpy.path.abspath(OUT_DIR_REL)
    files = sorted(glob.glob(os.path.join(out_dir, "frame_*.png")))
    if not files:
        log("no frames found in", out_dir); return None
    sc = bpy.data.scenes.new("MP4_Assembly")
    sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = RES_X, RES_Y, 100
    sc.render.fps = FPS
    seq = sc.sequence_editor_create()
    strips = seq.strips if hasattr(seq, "strips") else seq.sequences
    st = strips.new_image("frames", files[0], channel=1, frame_start=1)
    for f in files[1:]:
        st.elements.append(os.path.basename(f))
    sc.frame_start, sc.frame_end = 1, len(files)
    sc.view_settings.view_transform = "Standard"
    try:
        sc.sequencer_colorspace_settings.name = "sRGB"
    except Exception:
        pass
    try:
        sc.render.image_settings.media_type = "VIDEO"
    except Exception:
        pass
    sc.render.image_settings.file_format = "FFMPEG"
    sc.render.ffmpeg.format = "MPEG4"
    sc.render.ffmpeg.codec = "H264"
    sc.render.ffmpeg.constant_rate_factor = "HIGH"
    sc.render.ffmpeg.ffmpeg_preset = "GOOD"
    sc.render.ffmpeg.audio_codec = "NONE"
    sc.render.filepath = os.path.join(out_dir, "cyberpunk_london_eye.mp4")
    bpy.ops.render.render(animation=True, scene=sc.name)
    log("MP4 written:", sc.render.filepath)
    return sc.render.filepath


# ----------------------------------------------------------------------------
# SUMMARY
# ----------------------------------------------------------------------------
def summary(scene):
    print("\n" + "=" * 70 + "\nCYBERPUNK LONDON EYE - BUILD SUMMARY\n" + "=" * 70)
    print(f"Render: {scene.render.engine}  {scene.render.resolution_x}x{scene.render.resolution_y}  "
          f"{scene.render.fps} fps  frames {scene.frame_start}-{scene.frame_end}  samples {scene.cycles.samples}")
    print(f"Output: {OUT_DIR_REL}frame_####.png  (+ MP4 via --mp4)")
    by_type = {}
    for o in scene.objects:
        by_type.setdefault(o.type, []).append(o.name)
    print("\nObjects:")
    for t, names in sorted(by_type.items()):
        shown = ", ".join(names[:6]) + (f", ... (+{len(names) - 6})" if len(names) > 6 else "")
        print(f"  {t:8s} x{len(names):<3d} {shown}")
    print("\nKeyframes / animation:")
    for o in scene.objects:
        fcs = fcurves_of(o)
        if fcs:
            kf = sum(len(fc.keyframe_points) for fc in fcs)
            mods = sum(len(fc.modifiers) for fc in fcs)
            print(f"  OBJ {o.name:24s} {len(fcs)} fcurves, {kf} keys, {mods} noise mods")
    for m in bpy.data.materials:
        if m.node_tree and fcurves_of(m.node_tree):
            fcs = fcurves_of(m.node_tree)
            print(f"  MAT {m.name:24s} {len(fcs)} fcurves, {sum(len(f.keyframe_points) for f in fcs)} keys, "
                  f"{sum(len(f.modifiers) for f in fcs)} noise mods")
    ps = bpy.data.particles.get("RainSettings")
    if ps:
        print(f"  PARTICLES Rain: {ps.count} streaks, frames {ps.frame_start}..{ps.frame_end}, motion blur = {scene.render.use_motion_blur}")
    print("\nMissing external assets:")
    for label, p in (("Foreground alpha matte (man/railing)", FG_MASK_PATH), ("Depth map", DEPTH_PATH)):
        print(f"  [{'ok' if os.path.exists(p) else 'MISSING'}] {label}: {p}")
    print("  note: without the matte the man is not occluding wheel/rain/fog; without depth the photo is a flat plane (parallax-free push-in).")
    print("=" * 70 + "\n")


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
def build():
    scene = reset_scene()
    setup_render(scene)
    c_cam, c_env, c_fx = collection("Camera_Projection"), collection("Environment_Lights"), collection("FX_Neon_Rain_Water")
    cam = build_camera_and_projection(scene, c_cam)
    build_world(scene)
    build_volume(c_env)
    build_lights(c_env)
    build_neon_wheel(c_fx)
    build_signs(c_fx)
    build_rain(scene, c_fx)
    build_water(c_fx)
    animate_camera(cam)
    build_compositor(scene)
    setup_output(scene)
    bpy.ops.wm.save_as_mainfile(filepath=BLEND_PATH)          # so that '//' resolves next to the script
    scene.frame_set(F_START)
    summary(scene)
    return scene


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    scene = build()
    if "--range" in argv:
        i = argv.index("--range")
        scene.frame_start, scene.frame_end = int(argv[i + 1]), int(argv[i + 2])
    if "--preview" in argv:
        scene.render.resolution_percentage = int(os.environ.get("PREVIEW_PCT", 25))
        scene.cycles.samples = 24
    if "--frame" in argv:
        f = int(argv[argv.index("--frame") + 1])
        scene.frame_set(f)
        scene.render.filepath = OUT_DIR_REL + f"still_{f:04d}.png"
        bpy.ops.render.render(write_still=True)
    elif "--render" in argv:
        bpy.ops.render.render(animation=True)
    if "--mp4" in argv:
        assemble_mp4()
