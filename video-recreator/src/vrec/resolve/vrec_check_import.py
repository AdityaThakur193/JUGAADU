"""Run inside DaVinci Resolve: Workspace > Scripts > vrec_check_import (needs a Python
install Resolve recognises; the Lua twin, vrec_import_latest, works without one).

Imports the newest vrec timeline.xml (from ~/.vrec/last_export.json) into the current project
and writes resolve_import_report.json next to it, so `vrec check-resolve <job>` can compare
what Resolve built with what vrec meant to write. Uses only Resolve's own scripting API
(the `resolve` global that Resolve defines for menu scripts); it changes nothing except adding
one timeline (and its clips) to the current project.
"""

import json
import os
import time
import traceback

INFO = os.path.join(os.path.expanduser("~"), ".vrec", "last_export.json")


def main(app):  # app = Resolve's `resolve` object
    report = {"ok": False, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    out_path = os.path.join(os.path.expanduser("~"), ".vrec", "resolve_import_report.json")
    try:
        with open(INFO, encoding="utf-8") as fh:
            info = json.load(fh)
        xml = info["xml"]
        out_path = os.path.join(os.path.dirname(xml), "resolve_import_report.json")
        report["xml"] = xml
        report["product"] = app.GetProductName() + " " + app.GetVersionString()
        project = app.GetProjectManager().GetCurrentProject()
        if project is None:
            raise RuntimeError("No project is open in Resolve. Open or create one first.")
        pool = project.GetMediaPool()
        name = "vrec check " + time.strftime("%H%M%S")
        timeline = pool.ImportTimelineFromFile(xml, {"timelineName": name,
                                                     "importSourceClips": True})
        if not timeline:
            raise RuntimeError("Resolve refused the XML (ImportTimelineFromFile returned None).")
        report["timeline"] = timeline.GetName()
        report["start_frame"] = timeline.GetStartFrame()
        report["end_frame"] = timeline.GetEndFrame()
        report["video_tracks"] = timeline.GetTrackCount("video")
        report["audio_tracks"] = timeline.GetTrackCount("audio")
        items = timeline.GetItemListInTrack("video", 1) or []
        report["v1_clips"] = len(items)
        report["markers"] = len(timeline.GetMarkers() or {})
        report["fps"] = timeline.GetSetting("timelineFrameRate")
        report["width"] = timeline.GetSetting("timelineResolutionWidth")
        report["height"] = timeline.GetSetting("timelineResolutionHeight")
        offline = []
        durations = []
        for item in items:
            durations.append(item.GetDuration())
            mpi = item.GetMediaPoolItem()
            if mpi is None or not mpi.GetClipProperty("File Path"):
                offline.append(item.GetName())
        report["v1_total_frames"] = sum(durations)
        report["offline_clips"] = offline
        report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print("vrec: wrote " + out_path)
    print(json.dumps(report, indent=2))


main(resolve)  # noqa: F821  (defined by Resolve for menu scripts)
