import bpy
from bpy.app.handlers import persistent
import os
import time
import subprocess
import ctypes
import re
import sys
import shutil

# Initializing Values
is_running = False
last_depsgraph_ss_time = 0.0
file_index = 0
# Folder chosen when recording started. Kept here (not read from the scene on
# every shot) so the capture path never has to touch scene data.
recording_folder = ""

FRAME_NAME_RE = re.compile(r"^(\d+)\.(png|jpg)$", re.IGNORECASE)


class StepRecoderPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    show_cpp_console: bpy.props.BoolProperty(
        name="Show SS server App Console",
        description="Show console window for external SS server app for debugging",
        default=False,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "show_cpp_console")


def numeric_sort_key(filename):
    # Extract the first number from the filename for sorting
    match = re.search(r'\d+', filename)
    return int(match.group()) if match else float('inf')


def list_frames(folder):
    """Finished frames only (N.png / N.jpg), numerically sorted.
    Skips the helper's in-progress '*.part' files and anything else."""
    if not os.path.isdir(folder):
        return []
    return sorted((f for f in os.listdir(folder) if FRAME_NAME_RE.match(f)),
                  key=numeric_sort_key)


def get_strips(seq_editor):
    # Blender 4.4 renamed `sequences` to `strips`; 5.0 removed the old name.
    if hasattr(seq_editor, "strips"):
        return seq_editor.strips
    return seq_editor.sequences


def get_blender_window_title():
    if not sys.platform.startswith("win"):
        return "Blender"
    user32 = ctypes.windll.user32

    hwnd = user32.GetForegroundWindow()

    length = user32.GetWindowTextLengthW(hwnd)
    buff = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buff, length + 1)

    return buff.value


def tag_redraw_all():
    wm = bpy.context.window_manager
    if wm is None:
        return
    for window in wm.windows:
        for area in window.screen.areas:
            area.tag_redraw()


screenshot_process = None


def start_external_app():
    """Launch the capture helper. Returns True if it started."""
    global screenshot_process
    directory = os.path.dirname(os.path.abspath(__file__))
    addon_prefs = bpy.context.preferences.addons[__package__].preferences
    show_console = addon_prefs.show_cpp_console

    if sys.platform.startswith("win"):
        app_path = os.path.join(directory, "extras", "SS_ServerApp.exe")
        if not os.path.exists(app_path):
            print("[ERROR] Missing helper: %s" % app_path)
            return False
        CREATE_NEW_CONSOLE = 0x00000010
        flags = CREATE_NEW_CONSOLE if show_console else subprocess.CREATE_NO_WINDOW
        screenshot_process = subprocess.Popen(
            [app_path], stdin=subprocess.PIPE, creationflags=flags, text=True
        )
        print("[INFO] Windows screenshot app launched.")
        return True

    helper = os.path.join(directory, "extras", "sr_capture_linux.py")
    if not os.path.exists(helper):
        print("[ERROR] Missing helper: %s" % helper)
        return False

    # SYSTEM python, not Blender's bundled one - the helper needs the
    # distro's PyGObject and GStreamer typelibs, which Blender's python lacks.
    python_bin = shutil.which("python3") or "/usr/bin/python3"

    cmd = [python_bin, helper, "--source", "both"]
    try:
        screenshot_process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=None if show_console else subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
    except OSError as e:
        print("[ERROR] Could not launch capture helper: %s" % e)
        screenshot_process = None
        return False
    print("[INFO] Linux capture helper launched: %s" % " ".join(cmd))
    return True


def helper_alive():
    return screenshot_process is not None and screenshot_process.poll() is None


def send_screenshot_command(filepath, image_format, qlty_str, onlyCaptureBlenderwindow=0, blenderWindowTitle="Blender"):
    if not helper_alive() or screenshot_process.stdin is None:
        print("[ERROR] Screenshot process not running.")
        return False
    cmd = f"SS|{filepath}|{image_format}|{qlty_str}|{onlyCaptureBlenderwindow}|{blenderWindowTitle}\n"
    try:
        screenshot_process.stdin.write(cmd)
        screenshot_process.stdin.flush()
    except Exception as e:
        print(f"[ERROR] Failed to send command to screenshot process: {e}")
        return False
    print(f"[INFO] Sent command: {cmd.strip()}")
    return True


def kill_external_app():
    global screenshot_process
    proc = screenshot_process
    screenshot_process = None
    if proc is None or proc.poll() is not None:
        return
    try:
        if proc.stdin:
            proc.stdin.write("Q\n")
            proc.stdin.flush()
            proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=3)
    except Exception:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
    print("[INFO] Screenshot helper stopped.")


# ---------------------------------------------------------------------------
# Recording state
# ---------------------------------------------------------------------------
def add_depsgraph_handler():
    handlers = bpy.app.handlers.depsgraph_update_post
    if take_screenshot_onEvents not in handlers:
        handlers.append(take_screenshot_onEvents)


def remove_depsgraph_handler():
    handlers = bpy.app.handlers.depsgraph_update_post
    while take_screenshot_onEvents in handlers:
        handlers.remove(take_screenshot_onEvents)


def stop_recording():
    global is_running
    is_running = False
    remove_depsgraph_handler()
    if bpy.app.timers.is_registered(watch_helper):
        bpy.app.timers.unregister(watch_helper)
    kill_external_app()
    tag_redraw_all()


def watch_helper():
    """Stop cleanly if the helper exits on its own (picker cancelled,
    missing GStreamer, crash...), instead of leaving the UI saying
    'Recording Active' with nothing being captured."""
    if not is_running:
        return None
    if not helper_alive():
        print("[WARNING] Capture helper exited - stopping recording.")
        stop_recording()
        return None
    return 1.0


@persistent
def take_screenshot_onEvents(scene, depsgraph):
    """depsgraph_update_post handler.

    IMPORTANT: this must never write to bpy data (scene, render settings,
    images...). Any write tags the depsgraph, which fires this handler again,
    and in the Compositor it also re-runs the whole node tree -> the result
    updates the Viewer image -> another depsgraph update -> another
    screenshot -> ... forever, even while you sit idle.
    """
    global last_depsgraph_ss_time

    if not is_running:
        return

    now = time.monotonic()
    if now - last_depsgraph_ss_time < scene.timelapse_interval:
        return
    last_depsgraph_ss_time = now

    queue_screenshot(scene)


def queue_screenshot(scene):
    global file_index

    image_format = scene.timelapse_image_format
    extension = 'jpg' if image_format == 'JPEG' else 'png'
    qlty_str = str(int(scene.timelapse_jpeg_quality)) if image_format == 'JPEG' else "100"

    onlyCaptureBlender = 1 if scene.timelapse_isolate_blender else 0
    if scene.timelapse_rec_only_3D_Viewport:
        window_name = "3D Viewport"
    else:
        window_name = get_blender_window_title()

    file_index += 1
    filepath = os.path.join(recording_folder, f"{file_index}.{extension}")

    # Small delay so the UI has redrawn the change before the helper grabs it.
    def screenshot_callback():
        take_screenshot(filepath, extension, qlty_str, onlyCaptureBlender, window_name)
        return None

    bpy.app.timers.register(screenshot_callback, first_interval=0.03)


def take_screenshot(filepath, extension, qlty_str, onlyCaptureBlender, window_name):
    if not is_running:
        return
    print(f"[INFO] Taking screenshot: {filepath}")
    if not send_screenshot_command(filepath, extension, qlty_str, onlyCaptureBlender, window_name):
        stop_recording()


# UI Panel
class TimelapsePanel(bpy.types.Panel):
    bl_label = "Blender Recorder"
    bl_idname = "VIEW3D_PT_timelapse"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Blender Recorder"

    def draw(self, context):
        layout = self.layout

        box = layout.box()
        box.enabled = not is_running
        box.prop(context.scene, "timelapse_folder", text="Output Folder")

        box1 = layout.box()
        box1.prop(context.scene, "timelapse_interval", text="Interval (s)")
        #box1.prop(context.scene, "timelapse_isolate_blender", text="Isolate Blender Window")
        #box2 = box1.box()
        #box2.enabled = context.scene.timelapse_isolate_blender
        #box2.prop(context.scene, "timelapse_rec_only_3D_Viewport", text="Isolate 3D Viewport")
        box1.prop(context.scene, "timelapse_image_format", text="Image Format")
        if context.scene.timelapse_image_format == 'JPEG':
            box1.prop(context.scene, "timelapse_jpeg_quality", text="JPEG Quality")

        if is_running:
            layout.operator("timelapse.stop", text="Stop Recording", icon='EVENT_MEDIASTOP')
        else:
            layout.operator("timelapse.start", text="Start Recording", icon='PLAY').tooltip = "Start recording timelapse screenshots"

        layout.separator(type='SPACE')
        postPro = layout.column(heading="Post Processing")
        postPro.enabled = not is_running

        postPro.operator("timelapse.manage_video", text="Manage Timelapse Video", icon='SEQUENCE').tooltip = "Manage the timelapse video. this will open a new workspace with the video editing template and load the screenshots as an image sequence."
        postPro.operator("timelapse.export_video", text="Export to Video", icon='FILE_MOVIE').tooltip = "Export the screenshots to a video file. this will create a new folder in the base folder and save the video in MP4 there."

        layout.separator(type='LINE')
        layout.label(text="Status:", icon='INFO')
        if is_running:
            layout.label(text="Recording Active", icon='RECORD_ON')
        else:
            layout.label(text="Not Recording", icon='RECORD_OFF')


class StartTimelapseOperator(bpy.types.Operator):
    bl_idname = "timelapse.start"
    bl_label = "Start Timelapse"

    tooltip: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, operator):
        return operator.tooltip

    def execute(self, context):
        global is_running, file_index, recording_folder, last_depsgraph_ss_time

        if is_running:
            self.report({"WARNING"}, "Timelapse already running.")
            return {'FINISHED'}

        base_folder = bpy.path.abspath(context.scene.timelapse_folder)
        screenshot_folder = os.path.join(base_folder, "screenshots")

        try:
            os.makedirs(screenshot_folder, exist_ok=True)
        except OSError as e:
            self.report({"ERROR"}, f"Cannot create screenshot folder: {e}")
            return {'CANCELLED'}

        # Continue numbering after the last existing frame (never overwrite it).
        indices = [int(FRAME_NAME_RE.match(f).group(1)) for f in list_frames(screenshot_folder)]
        file_index = max(indices) if indices else 0

        if not start_external_app():
            self.report({"ERROR"}, "Could not start the capture helper (see system console).")
            return {'CANCELLED'}

        context.scene.timelapse_screenshot_folder = screenshot_folder
        recording_folder = screenshot_folder
        last_depsgraph_ss_time = 0.0
        is_running = True
        add_depsgraph_handler()
        if not bpy.app.timers.is_registered(watch_helper):
            bpy.app.timers.register(watch_helper, first_interval=1.0, persistent=True)

        self.report({"INFO"}, "Timelapse recording started.")
        return {'FINISHED'}


class StopTimelapseOperator(bpy.types.Operator):
    bl_idname = "timelapse.stop"
    bl_label = "Stop Timelapse"

    def execute(self, context):
        stop_recording()
        self.report({"INFO"}, "Timelapse stopped.")
        return {'FINISHED'}


class ExportAsVideoOperator(bpy.types.Operator):
    bl_idname = "timelapse.export_video"
    bl_label = "export ss to mp4 Video"

    tooltip: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, operator):
        return operator.tooltip

    def execute(self, context):
        if not bpy.data.is_saved or bpy.data.is_dirty:
            self.report({"ERROR"}, "Please save your Blender file first.")
            return {'CANCELLED'}

        base_folder = bpy.path.abspath(context.scene.timelapse_folder)
        screenshot_folder = os.path.join(base_folder, "screenshots")
        video_folder = os.path.join(base_folder, "videos")
        context.scene.timelapse_video_folder = video_folder

        try:
            os.makedirs(video_folder, exist_ok=True)
        except OSError as e:
            self.report({"ERROR"}, f"Cannot create video folder: {e}")
            return {'CANCELLED'}

        video_file = os.path.join(video_folder, "timelapse.mp4")

        try:
            exportAsVideo(screenshot_folder, video_file)
            self.report({"INFO"}, f"Video created: {video_file}")
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {'CANCELLED'}

        return {'FINISHED'}


def exportAsVideo(tl_output_folder, video_file):
    images = list_frames(tl_output_folder)
    if not images:
        raise ValueError("No screenshots found!")

    first_image = bpy.data.images.load(os.path.join(tl_output_folder, images[0]))
    width, height = first_image.size
    bpy.data.images.remove(first_image)
    if width % 2: width += 1
    if height % 2: height += 1

    temp_scene = bpy.data.scenes.new("TempTimelapseScene")
    try:
        temp_scene.render.resolution_x = width
        temp_scene.render.resolution_y = height
        temp_scene.render.resolution_percentage = 100
        settings = temp_scene.render.image_settings
        # Blender 5.0+ selects video output through media_type.
        if hasattr(settings, "media_type"):
            settings.media_type = 'VIDEO'
        settings.file_format = 'FFMPEG'
        temp_scene.render.ffmpeg.format = 'MPEG4'
        temp_scene.render.ffmpeg.codec = 'H264'
        temp_scene.render.filepath = bpy.path.abspath(video_file)

        seq_editor = temp_scene.sequence_editor_create()
        strip = get_strips(seq_editor).new_image(
            name="Timelapse",
            filepath=os.path.join(tl_output_folder, images[0]),
            channel=1,
            frame_start=1
        )
        for img in images[1:]:
            strip.elements.append(img)

        temp_scene.frame_start = 1
        temp_scene.frame_end = len(images)

        bpy.ops.render.render(animation=True, scene=temp_scene.name)
    finally:
        bpy.data.scenes.remove(temp_scene)


def ShowMessageBox(message="", title="Message Box", icon='INFO'):

    def draw(self, context):
        self.layout.label(text=message)

    bpy.context.window_manager.popup_menu(draw, title=title, icon=icon)


class ManageTimelapseOperator(bpy.types.Operator):
    bl_idname = "timelapse.manage_video"
    bl_label = "Manage Timelapse Video"

    tooltip: bpy.props.StringProperty()

    @classmethod
    def description(cls, context, operator):
        return operator.tooltip

    def execute(self, context):
        scene = context.scene

        if not bpy.data.is_saved:
            ShowMessageBox("Please save your Blender file first.", "Unsaved Blender file", icon='ERROR')
            return {'CANCELLED'}

        # Check everything BEFORE wiping the scene, so a failed check never
        # leaves the user looking at an emptied file.
        screenshot_folder = os.path.join(bpy.path.abspath(scene.timelapse_folder), "screenshots")
        images = list_frames(screenshot_folder)
        if not images:
            self.report({"ERROR"}, f"No screenshots found in {screenshot_folder}")
            return {'CANCELLED'}

        original_path = bpy.data.filepath
        base, ext = os.path.splitext(original_path)
        new_path = base + "_timelapse.blend"
        if os.path.exists(new_path):
            print("[INFO] File already exists")
            ShowMessageBox("Process aborted! File already exists: " + new_path, "File already exists", icon='ERROR')
            return {'CANCELLED'}

        directory = os.path.dirname(os.path.abspath(__file__))
        template_path = os.path.join(directory, "video editing template", "video editing template.blend")
        if not os.path.exists(template_path):
            self.report({"ERROR"}, f"Missing template: {template_path}")
            return {'CANCELLED'}

        try:
            bpy.ops.wm.save_mainfile()
        except Exception as e:
            print(f"[ERROR] Failed to save the current file: {e}")
            ShowMessageBox("Could not save your Blender file.", "Save failed", icon='ERROR')
            return {'CANCELLED'}

        # clean all objects and data in the current scene
        for obj in list(scene.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.ops.outliner.orphans_purge()

        # Append the "Video Editing" workspace and delete all others
        print(f"[INFO] Appending workspace from: {template_path}")
        bpy.ops.workspace.append_activate(idname="Video Editing", filepath=template_path)

        workspaces = [ws for ws in bpy.data.workspaces if ws != context.workspace and ws.name not in ("Video Editing", "Layout")]
        print(f"[INFO] Deleting workspaces: {workspaces}")
        bpy.data.batch_remove(ids=workspaces)

        layout_ws = bpy.data.workspaces.get("Layout")
        if layout_ws is not None:
            layout_ws.name = "Preview"
            for screen in layout_ws.screens:
                for area in screen.areas:
                    if area.type == 'VIEW_3D':
                        area.type = 'SEQUENCE_EDITOR'
                        for space in area.spaces:
                            if space.type == 'SEQUENCE_EDITOR':
                                space.view_type = 'PREVIEW'  # Shows video preview in Sequencer
                                space.display_mode = 'IMAGE'
                        print("[INFO] Replaced 3D View with Sequencer preview in Preview workspace.")
                        break

        # Load screenshots as image sequence
        seq_editor = scene.sequence_editor or scene.sequence_editor_create()
        strip = get_strips(seq_editor).new_image(
            name="TimelapseSeq",
            filepath=os.path.join(screenshot_folder, images[0]),
            channel=1,
            frame_start=1
        )
        for img in images[1:]:
            strip.elements.append(img)

        scene.frame_start = 1
        scene.frame_end = len(images)

        # Save As a new .blend file and open it
        bpy.ops.wm.save_as_mainfile(filepath=new_path, copy=True)
        self.report({"INFO"}, f"Saved as: {new_path}")
        bpy.ops.wm.open_mainfile(filepath=new_path)

        return {'FINISHED'}
