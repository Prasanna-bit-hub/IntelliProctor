"""The session log: what the proctoring system and reviewers did to a session.

Warnings, the auto-end, emergency requests and their decisions, and reviewers' changes are
recorded here. The detail page, the timeline and the PDF all read :func:`log_dict`, so they
describe each entry in the same words. Entries never change the integrity score.
"""

from __future__ import annotations

from datetime import datetime

from .models import ExamSession, SessionLog, iso, utcnow
from .outcome import LABELS as OUTCOME_LABELS
from .rules import rule_for

SYSTEM, CANDIDATE = "system", "candidate"

TITLES = {
    "warning": "Warning shown",
    "final_warning": "Final warning shown",
    "warning_acknowledged": "Final warning acknowledged",
    "auto_ended": "Exam ended automatically",
    "ended_by_admin": "Ended by a reviewer",
    "connection_lost": "Ended: the candidate’s page stopped responding",
    "resume_requested": "Emergency request sent",
    "resume_cancelled": "Emergency request withdrawn",
    "resume_approved": "Resume approved",
    "resume_declined": "Resume declined",
    "resumed": "Back in the exam",
    "locked": "Exam locked",
    "lock_reason": "Something else seen while locked",
    "unlocked": "Exam unlocked",
    "brief_exit": "Brief exit forgiven",
    "exit_flagged": "Left the exam: recorded only",
    "text_version_on": "Questions shown as normal text",
    "text_version_off": "Questions shown as pictures again",
    "verdict_changed": "Verdict changed",
    "outcome_changed": "Outcome changed",
    "result_released": "Result emailed",
    "result_corrected": "Correction emailed",
    "result_held": "Result email held back",
    "email_resent": "Email sent again",
    "id_submitted": "ID photos sent",
    "id_held": "Waiting for an ID decision",
    "id_allowed": "Carried on without an ID match",
    "id_timed_out": "No ID decision in time",
    "id_approved": "ID approved",
    "id_rejected": "ID rejected",
    "id_retake_requested": "ID photos asked for again",
    "id_photo_deleted": "ID photos deleted",
    "id_recheck": "ID to be checked again",
    "unflagged": "Unflagged",
    "retake_allowed": "Retake allowed",
    "retake_withdrawn": "Fresh attempt taken back",
    "retake_started": "Checked in for another attempt",
    "access_blocked": "Candidate ID blocked",
    "access_unblocked": "Candidate ID unblocked",
    "checkin_refused": "Tried to check in again",
    "name_differs": "Name differs from previous attempt",
}

ID_DOCUMENT_WORDS = {"college_id": "a college ID card", "aadhaar": "a masked Aadhaar",
                     "driving_licence": "a driving licence", "pan": "a PAN card",
                     "passport": "a passport"}
ID_BAND_WORDS = {"match": "the face matched", "weak": "the face was a weak match",
                 "no_match": "the face didn’t match", "unreadable": "no face could be read"}
ID_WHY_WORDS = {"weak": "a weak match", "no_match": "no match after every try",
                "unreadable": "no readable face on the ID",
                "together": "the face beside the ID didn’t match",
                "roster": "the check-in face doesn’t match the roster photo",
                "roster_vouches": "no ID match, but the roster photo matched",
                "no_checkin_face": "no face was checked in to compare the ID with"}

VERDICT_WORDS = {"CLEAN": "Clean", "REVIEW": "Review", "FLAGGED": "Flagged"}


def log_entry(session: ExamSession, kind: str, *, actor: str = SYSTEM, score: int | None = None,
              note: str | None = None, at: datetime | None = None, **data) -> SessionLog:
    entry = SessionLog(kind=kind, actor=actor, score=score, note=note, at=at or utcnow(),
                       data=data or None)
    session.log.append(entry)
    return entry


def _minutes(seconds: int) -> str:
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def _resized(before: dict | None, after: dict | None) -> str:
    """How the page's size changed when the exam locked: evidence of a side panel."""
    sizes = [f"{round(v['width'])} × {round(v['height'])}" for v in (before, after)
             if v and v.get("width") and v.get("height")]
    if len(sizes) < 2 or sizes[0] == sizes[1]:
        return ""
    return f"The page went from {sizes[0]} to {sizes[1]}. "


def describe(entry: SessionLog) -> str:
    """One plain sentence about the entry, for reviewers."""
    data = entry.data or {}
    score = entry.score
    match entry.kind:
        case "warning":
            return f"Integrity fell to {score}. The candidate was asked to keep their face in view."
        case "final_warning":
            return (f"Integrity fell to {score}. The candidate was told one more serious issue "
                    "would end the exam.")
        case "warning_acknowledged":
            return "The candidate confirmed they had read the final warning."
        case "auto_ended":
            return (f"Integrity fell to {score}, below this session’s limit of "
                    f"{data.get('threshold')}. The answers saved so far were marked.")
        case "ended_by_admin":
            return "The answers saved so far were marked."
        case "connection_lost":
            return "No contact from the candidate’s page, so the session was closed."
        case "locked":
            rule = rule_for(data.get("reason", "")) or {}
            return (f"{rule.get('label', 'The candidate left the exam')}. "
                    f"{_resized(data.get('before'), data.get('after'))}The questions were hidden "
                    "and the clock stopped.")
        case "lock_reason":
            rule = rule_for(data.get("reason", "")) or {}
            return (f"{rule.get('label', 'Another reason')}. "
                    f"{_resized(data.get('before'), data.get('after'))}This is now the reason the "
                    "exam is locked.")
        case "unlocked":
            text = "The candidate can go back once they’re in fullscreen with no side panel open."
            return f"Unlocked after a possible network outage. {text}" if data.get("outage") \
                else text
        case "brief_exit":
            rule = rule_for(data.get("reason", "")) or {}
            return (f"{rule.get('label', 'The candidate left the exam')}. They were back in "
                    f"fullscreen after {round(data.get('away_seconds') or 0)} s, so the exam "
                    "didn’t wait for a reviewer.")
        case "exit_flagged":
            rule = rule_for(data.get("reason", "")) or {}
            return (f"{rule.get('label', 'The candidate left the exam')}. "
                    f"{_resized(data.get('before'), data.get('after'))}This drive doesn’t lock, "
                    "so the exam went on.")
        case "resume_requested":
            return f"Integrity {score} when sent."
        case "resume_approved" | "resumed":
            parts = []
            if data.get("threshold") is not None:
                parts.append(f"From now on the exam ends below {data['threshold']}.")
            if data.get("stopped_seconds") is not None:
                parts.append(f"Stopped for {_minutes(data['stopped_seconds'])}, added to the "
                             "candidate’s time.")
            if data.get("rewarned"):
                parts.append("The final warning was shown again; the exam ends if integrity "
                             "falls any further.")
            return " ".join(parts)
        case "verdict_changed":
            new = VERDICT_WORDS.get(data.get("verdict"), "the calculated verdict")
            return f"Set to {new}." if data.get("verdict") else "Back to the calculated verdict."
        case "outcome_changed":
            new = OUTCOME_LABELS.get(data.get("outcome"))
            return f"Set to {new}." if new else "Back to the calculated outcome."
        case "result_released":
            return f"The result went to the candidate: {_shortlisted(data)}."
        case "result_corrected":
            return (f"The outcome changed after the result was sent, so the candidate was told: "
                    f"{_shortlisted(data)}.")
        case "result_held":
            return ("The outcome changed to Needs review before the result went out, so it "
                    "wasn’t sent. Release it again once it’s decided.")
        case "email_resent":
            return f"The {data.get('email', 'email')} email was sent again."
        case "id_submitted":
            document = ID_DOCUMENT_WORDS.get(data.get("document"), "an ID")
            band = ID_BAND_WORDS.get(data.get("band"), "")
            return f"The candidate photographed {document}: {band}." if band else ""
        case "id_held":
            return (f"The candidate is waiting for a reviewer: "
                    f"{ID_WHY_WORDS.get(data.get('why'), 'the ID needs a look')}.")
        case "id_allowed":
            return (f"The drive lets candidates carry on, flagged: "
                    f"{ID_WHY_WORDS.get(data.get('why'), 'the ID needs a look')}.")
        case "id_timed_out":
            return (f"Nobody decided within {data.get('minutes', 10)} minutes, so the candidate "
                    "carried on, flagged.")
        case "id_approved":
            return "A reviewer confirmed the ID belongs to the candidate."
        case "id_rejected":
            return ("The session was ended and the outcome set to Not eligible. This candidate "
                    "ID can’t check in to the drive again unless a reviewer unblocks it.")
        case "id_retake_requested":
            if data.get("ask") == "number_visible":
                return ("The candidate was asked to retake the Aadhaar photo with the number "
                        "covered.")
            return "The candidate was asked to take their ID photos again."
        case "id_recheck":
            return ("The candidate checked their face in again, so their ID has to be checked "
                    "again against the new face.")
        case "id_photo_deleted":
            return "The Aadhaar number could be read, so the ID photos were deleted at once."
        case "unflagged":
            text = f"The verdict is now {VERDICT_WORDS.get(data.get('verdict'), 'not Flagged')}."
            return text + (" The attempt had ended early, so they can check in for a fresh one."
                           if data.get("attempts") else "")
        case "retake_allowed":
            return f"They can check in once more, for attempt {data.get('attempt', 2)}."
        case "retake_withdrawn":
            return ("The attempt that unflagging gave wasn’t used, and this one was flagged "
                    "again or resumed.")
        case "retake_started":
            return f"Attempt {data.get('attempt', 2)} began."
        case "access_blocked":
            return ("This ID can’t check in to any exam." if data.get("all_exams")
                    else "This ID can’t check in to this exam.")
        case "access_unblocked":
            return ("The block for all exams was lifted." if data.get("all_exams")
                    else "The block on this exam was lifted.")
        case "checkin_refused":
            return "They were asked to contact the exam admin, and weren’t told why."
        case "name_differs":
            return f"Attempt {data.get('attempt', 1)} was under the name {data.get('previous')}."
    return ""


def _shortlisted(data: dict) -> str:
    return "shortlisted" if data.get("shortlisted") else "not shortlisted"


def log_dict(entry: SessionLog) -> dict:
    return {
        "id": entry.id,
        "at": iso(entry.at),
        "kind": entry.kind,
        "title": TITLES.get(entry.kind, entry.kind.replace("_", " ").capitalize()),
        "text": describe(entry),
        "actor": entry.actor,
        "score": entry.score,
        "note": entry.note,
        "data": entry.data or {},
    }
