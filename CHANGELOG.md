# Changelog

## 6.0.0 (unreleased)

Version 6 is about AI assistants. Opening a browser's side panel or leaving the exam locks it until an admin decides, and questions are harder to hand to an assistant. It raises the effort; it doesn't make cheating impossible. [What it can't see](docs/exam-lock-checklist.md#what-it-cant-see) is written down, with checks to run in each browser.

- **Exam lock.** Leaving fullscreen, another tab, another window or app, a page that gets narrower (a side panel), something covering the page (an extension's panel), a phone in several frames in a row, or a reload locks the exam. The questions go, the clock stops, answers are kept, and the server refuses questions and answers from any browser.
- **Three lock modes** for each drive. **Strict**: every lock waits for an admin. **Grace**, the setting for new and existing drives: one brief exit in each exam (a reload, another window, leaving fullscreen, a lost connection) is forgiven when the page is back in fullscreen within 8 seconds, by the server's clock. It costs 3 points and holds a pass for review. **Flag only**: nothing locks, each one is recorded. Side panels, extension panels and phones are never forgiven.
- **Network outages.** When 5 or more exams of a drive lose contact or reload within a minute, admins see “Possible network outage” and can unlock those together, with a note.
- **Only an admin lifts a lock that waits.** A live **Locked exams** panel shows who, why, when, a photo and earlier locks, with **Unlock** and **End exam**. Decisions are recorded with who and when. The candidate then goes back to fullscreen and passes the check again.
- **A check before the start.** Start stays off until the page is in fullscreen, fills the screen and has nothing beside or over it. The page says what locks the exam.
- **Heartbeats.** A page that goes quiet for a minute is locked, or flagged in a drive that only flags.
- **One question at a time**, sent when it's opened and drawn as a picture over a faint watermark of the candidate's ID. Copying, selecting, dragging and printing do nothing. New drives shuffle questions and options.
- **Time per question**, per section. The server keeps the clock.
- **Text version** for candidates who use a screen reader, given by an admin per candidate ID.
- **More signals on one timeline**: which question was on screen, repeated long looks to one spot (these cost points), what extensions add to the page, brief losses of focus, AI browsers, hard questions answered fast, and answers at a steady pace. Each says what was measured, in the same words on the page and in the PDF.
- **Privacy page.** `/privacy` tells candidates what's seen, kept and deleted, with this server's own retention times. Check-in and every email link to it.
- **Mailjet** is a fourth way to send email, next to Brevo, Resend and the console, with the same queue and retries. `render.yaml` now uses it. It needs a second value, `EMAIL_API_SECRET`.

**When you upgrade:** if your service is already on Render, add `EMAIL_API_SECRET` by hand and set `EMAIL_API_KEY` to Mailjet's, or set `EMAIL_PROVIDER` back to your provider in `render.yaml`. Migrations `0010` to `0012` run when the app starts and only add tables and columns. Existing drives get the **Grace** lock mode; set high-stakes ones to **Strict**. Someone has to watch the dashboard while an exam runs, because a locked candidate can't carry on without an admin. Candidates now need a computer: phones and tablets are turned away. Every question needs a connection to open.

Also fixed while building it: the access history could list entries in the wrong order when one fell on a whole second, and the session page showed “?” as the right answer of a question with several.

## 4.0.0 (unreleased)

Version 4 redesigns every page and closes the biggest hole in check-in: a flagged or finished candidate could simply check in again. It's built on version 5, so it covers those screens too.

- **Red pen on graph paper.** Every page, the PDF and the emails now look like an exam script on a marker's desk. Ink is data. Red pen is a problem: flagged, high severity, below the line, not eligible, dangerous actions. Highlighter means a person should look. Nothing else has a colour, and each also has a glyph and a word. The verdicts are rubber stamps, a score below the line gets a wavy underline, and the grid stays on the page, never behind text or tables.
- **Big numbers.** Integrity and marks are set large in Big Shoulders Display. The session page opens with integrity as a shield that fills to the score, with the drive's line dashed across it, then marks and outcome, and puts the rest in tabs.
- **Ten interactions**, in plain JavaScript under `static/js/ui/` and all on `/admin/components`: squash switches, hold to confirm, magnetic primary buttons, a gliding tab pill, skeletons that hand over to the content, buttons that become progress bars, menus that grow from their button, an expanding search (Ctrl+K), tilting sliders and the liquid shield. They work with mouse, touch and keyboard, and jump to their end state when reduced motion is on. The exam page only has two of them, because detection runs there.
- **Submitting is held** for 1.2 seconds, so nobody hands in by accident. So are deleting, ending an exam and blocking.
- **Attempts, blocks and retakes**, decided on the server. An ID that is in an exam, blocked, held for review or out of attempts can't check in. The candidate sees a neutral message and a reference code, never a reason. Reviewers can **unflag**, **allow a retake**, **block** (for one exam or all) and **unblock**, each with a note. See [Attempts, blocks and retakes](README.md#attempts-blocks-and-retakes).
- **Duplicate check-in alert.** Trying the ID of someone who is in the exam puts a high event on their session and alerts every reviewer. It costs them no points.
- **Drives** gain **Attempts for each candidate ID** and **Roster only**.
- **Attempts everywhere.** An Attempt column and a Blocked tab in the sessions list, the chain of attempts with links and the access history on the session page and in the PDF, and an Attempt column in the CSV. Only the latest attempt's result is emailed and counted per track.
- **Tables fit 1024 to 1440 px.** Long exam names are shortened with the whole name in a tooltip, less important columns give way first, and narrower screens scroll inside the table.

**When you upgrade:** drives that exist already allow one attempt per candidate ID, so someone who could check in twice before now can't. Raise **Attempts for each candidate ID** on a drive to allow more. Migration `0009` runs when the app starts and only adds a table and columns; sessions from before are numbered and linked then.

Also fixed while building it: a number copied from the PDF ran into the words after it.

## 5.0.0 (unreleased)

Version 5 makes IntelliProctor fit a recruitment drive: one exam for many roles, questions loaded from a spreadsheet, results that reach candidates by email, and an ID check that the right person is taking the test. It was built before version 4 (the redesign), so the redesign covers these screens too.

- **Drives and tracks.** Exams are now drives, managed under **Drives**. A drive offers tracks (roles such as Frontend Developer), each with its own pass mark and sections. A new drive starts with eight common tracks holding placeholder questions, and can't open while an offered track still has one.
- **Sections.** Each section draws its own random set of questions for every candidate, can share another track's pool (one Aptitude bank for every role), can have a cut-off below which the candidate isn't eligible, and can have a time limit. A timed section's clock starts when the candidate opens it, and answers in it close when it runs out.
- **Questions.** One right answer or several, with optional part marks and negative marks, a picture, and code between lines of three backticks. **Import questions** reads CSV or Excel in the template's columns and lists every row's problems before saving. **Export questions** writes the bank back out.
- **Who sits what.** Candidates pick their role from the drive's offered tracks, and the choice is locked once they start. Or the drive's candidate list assigns tracks by candidate ID; it can also hold each candidate's email.
- **Check-in.** Candidates enter their email twice. A listed candidate sees the list's address, partly hidden.
- **Results by email.** A receipt when the candidate submits; their result (marks per section, and shortlisted or not) when it's released; a correction if the outcome changes after that. No email mentions integrity, the verdict or a flag. Brevo or Resend over HTTP, with retries and a per-minute cap; locally, emails are written to `instance/outbox/`. **Emails** in the admin previews each kind, light and dark.
- **Releasing results.** Per drive: manual (a **Release results** page with a preview, or one session at a time), or automatic for clean results 30 minutes after submitting. A rejection that a proctoring flag is part of is never sent automatically, and Needs review is never sent until someone decides it. The session page lists every email with its status and **Send again**.
- **Figures per track.** The drive page shows candidates, average marks and the share shortlisted for each track, each with its own CSV. The sessions list has a Track column and filter, and the results CSV gains Email, Track, marks per section and the result email's status.
- **ID document check.** A check-in step after the face check-in, on by default for new drives: the candidate chooses their ID (college ID first; Aadhaar, masked, and the others under "No college ID with you?"), photographs it close up and then beside their face, from the camera only. The browser checks each photo (sharpness, glare, a face on the card, close enough) with YuNet, which now ships with the app; the server compares the card's face with the checked-in face in three bands (`ID_MATCH_THRESHOLD`, `ID_WEAK_THRESHOLD`). A weak match carries on for review. No match after three tries waits for a reviewer (or carries on flagged, if the drive says so, or once its time limit runs out). A roster photo outranks the card.
- **ID checks page.** Every ID that needs a reviewer, with both ID photos, the check-in and roster photos and the scores, a count on the nav, and live updates. Approve, reject (ends the session and blocks that candidate ID and that card on the drive), ask to retake, or delete an Aadhaar photo that shows the number at once. The session page, the PDF (in words, never the photos) and the Identity column show the ID check.
- **ID privacy.** ID photos are admin-only and deleted `ID_RETENTION_DAYS` (7) after the result is released. Nothing on the ID is read and no number is stored. The consent notice says so.
- **Measuring it.** `scripts/identity_eval.py --id` runs the browser's photo checks and the match on card and live photos of your own volunteers, and suggests bands once there are enough of them.
- **Candidates never see marks** on the exam page. The "Show candidates their marks when they submit" setting is gone; the done screen says where the result will be emailed.
- **Question bank files.** Import also reads a question bank file (`ID, Track, Topic, Difficulty, Question, Option A–D, Correct Option, Correct Answer, Explanation, Source`), maps its track names onto the standard tracks, and rejects a row whose letter doesn't hold its answer. Rows are matched by ID: importing a file again updates its questions, and the section's questions no longer in it are marked inactive (not drawn, kept for the papers that used them). Real questions replace placeholders. `flask import-questions` imports several files and prints a report. The template gains `topic`, `external_id` and `source` columns, and export writes the active questions.
- **Topic-balanced papers.** A section's draw is spread evenly across its topics (round-robin, random inside each), with optional fixed counts per topic, a cap, and a difficulty mix. The builder shows what each paper gets, the pool beside the draw, and a warning when the pool is under 3× the draw. Expert is a fourth difficulty level.
- **Code without backticks.** Lines that look like code or table rows are shown as code with their indentation, sentences as text. Code is shown without font ligatures, so `=>` and `!==` read as typed.
- **Large banks.** A drive with more than 500 questions sends each pool's questions a page at a time, with filters for topic, status and text or ID, instead of the whole bank with every change. A track with no questions can't be offered.

Migrations `0006`, `0007` and `0008` run when the app starts and only add tables and columns. Version 3 exams get one track and one section holding their questions, so their sessions and results stay as they were, and keep the ID check off until an admin turns it on.

Also fixed while building it: a new face check-in during check-in (after a reload) could replace the face the ID was checked against; now the ID is checked again.

## 3.0.0

Version 3 turns a proctoring log into an exam: marks, a pass or fail, and an outcome a reviewer can act on. It also checks that the person who checked in is the person taking the exam.

- **Exams and marking.** Exams and their questions are managed on the admin **Exams** page instead of in `EXAM_CODES`. Each choice is saved as the candidate makes it, and the server marks the paper however the exam ends. The answer key never leaves the server.
- **Outcome.** Marks and integrity decide Eligible, Needs review or Not eligible, with a one-line reason. A reviewer can override it after the exam with a note. Sessions list, session page and PDF show marks and outcome, and each exam has a results CSV.
- **Warnings and the automatic end.** The server warns the candidate below 70, gives a final warning below 60, and ends the exam below the exam's limit (50 by default) on a further fall. Answers saved so far are marked.
- **Emergency resume.** A stopped candidate can ask a reviewer to let them continue. A resume brings back their answers after a new camera check, doesn't count the stopped time, and lowers the limit by 15. Every warning, stop, request and decision is logged and shown on the session page and in the PDF.
- **No camera preview during the exam.** The candidate sees a "Proctoring active" marker. Detection works as before.
- **Identity check.** A liveness check (blink twice, turn left and right) and a check-in photo at the start, then the face is compared with it every 45 seconds and after a face comes back, other people leave the frame, or a resume. Two failures in a row raise "Identity mismatch". Optional roster photos per candidate ID; an Identity card, column, PDF section and CSV column. The server holds the reference and the threshold (`IDENTITY_THRESHOLD`) and decides; `scripts/identity_eval.py` measures it on your own photos. It helps a reviewer and isn't proof of identity.

Also fixed while building it:

- Requests from one candidate that arrived together could both show the final warning. They now run one at a time per session.
- The liveness check measures head turns from where the candidate's head rests, so a camera off to one side doesn't make it fail.

Migrations `0002` to `0005` run when the app starts and only add tables and columns.

## 2.0.0

Version 1 watched the webcam of the computer running the server, so it could never work online. Version 2 detects in the candidate's browser and sends the server only events and single snapshots.

The numbers below are from the list of bugs found in version 1. "Replaced" means the faulty code is gone and something else does that job.

### Detection

| # | Version 1 | Version 2 |
| --- | --- | --- |
| 1 | "Pitch" measured face height, so "head down" depended on how close you sat | Fixed. Real angles come from MediaPipe's transformation matrix. |
| 2 | "Gaze" was really head turn, and iris data went unused | Fixed. Gaze uses the eye-direction blendshapes, separately from head turn. |
| 3 | One open-mouth frame counted as talking | Fixed. The jaw has to move repeatedly over about 1.5 s. A yawn doesn't count, and a test covers it. |
| 4 | Time limits were never used, so every frame raised an alert | Fixed. Each rule must hold for a set time, then gives one event with a start, an end and a duration. |
| 5 | One 3-second limit was shared by every alert type, so alerts got lost | Fixed. Each rule has its own cooldown. |
| 6 | Arbitrary yaw scale and a threshold that fired constantly | Fixed. Limits are in degrees, measured from the candidate's own calibrated position. |

### Server

| # | Version 1 | Version 2 |
| --- | --- | --- |
| 7 | The camera was opened twice and locked at startup | Replaced. The server never opens a camera. |
| 8 | The video loop used 100% CPU and never ended | Replaced. There is no video stream. |
| 9 | Frames were shared between threads, and snapshots included debug text | Replaced. Snapshots are drawn straight from the candidate's own video, with nothing on top. |
| 10 | Alerts after "stop" saved old frames | Fixed. Events are only accepted during an exam, and each snapshot is taken at that moment. |
| 11 | Two alerts in one second overwrote each other's image | Fixed. Each file is named after its event's unique ID. |
| 12 | No route served the images, so all of them were broken | Fixed. Signed-in admins get them from `/admin/snapshots/<event>`. |
| 13 | Reset left image files behind, and anyone could do it | Fixed. Deleting needs an admin sign-in and removes the snapshots too. Old snapshots also expire. |
| 14 | Two database files, and a path that depended on the current folder | Fixed. One database, set by `DATABASE_URL`, with an absolute default path. |
| 15 | Hardcoded secret key, and debug mode open to the network | Fixed. Production won't start without `SECRET_KEY`. Debug is off, and local runs listen on this computer only. |
| 16 | Relative model path and a duplicate model file | Fixed. One copy of the original model is kept in `models/`. The browser uses an exported version. |
| 17 | Missing, unused and unpinned packages | Fixed. Everything is pinned, and the server needs no machine-learning packages. The suspected crash between MediaPipe and NumPy was real; neither is used on the server now. |
| 18 | Any website could open a live connection | Fixed. Only the site's own address is accepted, and only signed-in admins get live updates. |

### Scoring and data

| # | Version 1 | Version 2 |
| --- | --- | --- |
| 19 | The score was worked out in four places with two formulas | Fixed. `compute_score()` is the only one. A test checks that the PDF matches the dashboard. |
| 20 | No sessions, candidates or exams | Fixed. Every event belongs to one candidate's session for one exam. |

### Pages

| # | Version 1 | Version 2 |
| --- | --- | --- |
| 21 | Lists showed the oldest first | Fixed. Sessions are newest first. Events inside a session run in time order, to match the timeline. |
| 22 | The admin dashboard had no styles | Replaced by a new design for every page. |
| 23 | "Candidates: 1" was typed into the page | Fixed. Counts come from the database. |
| 24 | The chart was rebuilt for every alert | Fixed. It is created once and updated in place. |
| 25 | Server data was inserted as HTML | Fixed. It is only ever written as text, and a content security policy blocks inline scripts. |
| 26 | Tab and fullscreen alerts fired when nothing was running | Fixed. They only count while the exam runs. |
| 27 | The Start button had two click handlers | Replaced. No page has inline scripts. |
| 28 | Chart.js came from an unpinned address | Fixed. Version 4.6.3 is served from the project itself. |

### Repository

| # | Version 1 | Version 2 |
| --- | --- | --- |
| 29 | Snapshots, databases, reports and a duplicate model in the folder | Fixed. They are removed, and `.gitignore` covers them. One version 1 report, four old screenshots and the duplicate model are still in the git history; snapshots and databases were never committed. |

### Also new

- Check-in with a consent notice, a setup check, calibration, an exam view and a thank-you page.
- Admin sign-in, live sessions list, event timeline, snapshot viewer, verdict changes with a note, and a PDF report.
- Snapshot retention, rate limits, upload checks and an automated test suite.
- Deployment files for Render and Supabase.

### Removed

- The Python detectors were deleted rather than kept in a `legacy/` folder. Version 1 is still available under the git tag `v1`.
