"""Curated, human-first coaching messages."""
TIPS = {
    "loose_thread": "Trim the loose thread and send a clear photo.",
    "uneven_stitch": "Check the stitch line and sew it evenly.",
    "puckered_seam": "Press the seam flat and send the photo again.",
    "handle_not_centred": "Check that both handles are centred.",
    "colour_variation": "Compare the piece with the requested colour in daylight.",
}

def member_message(recommendation, result=None, lang="en"):
    if recommendation == "retake":
        return result.get("summary", "Please send the photo again.") + " " + result.get("tip", "")
    if recommendation == "needs_attention":
        return "Please look at this before the leader checks: " + (result.get("summary", "A possible issue was spotted.") if result else "A possible issue was spotted.")
    if recommendation == "looks_ok":
        return "✅ Looks good. Sent to your leader."
    return "Sent to your leader to check. ⏳"
