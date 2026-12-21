# Changelog

## 5.0.0 (unreleased)

Version 5 makes IntelliProctor fit a recruitment drive: one exam for many roles, questions loaded from a spreadsheet, and results that reach candidates by email. It's built before version 4 (the redesign), so the redesign covers these screens too. ID document verification comes next, in a later part of this version.

- **Drives and tracks.** Exams are now drives, managed under **Drives**. A drive offers tracks (roles such as Frontend Developer), each with its own pass mark and sections. A new drive starts with eight common tracks holding placeholder questions, and can't open while an offered track still has one.
- **Sections.** Each section draws its own random set of questions for every candidate, can share another track's pool (one Aptitude bank for every role), can have a cut-off below which the candidate isn't eligible, and can have a time limit. A timed section's clock starts when the candidate opens it, and answers in it close when it runs out.
- **Questions.** One right answer or several, with optional part marks and negative marks, a picture, and code between lines of three backticks. **Import questions** reads CSV or Excel in the template's columns and lists every row's problems before saving. **Export questions** writes the bank back out.
- **Who sits what.** Candidates pick their role from the drive's offered tracks, and the choice is locked once they start. Or the drive's candidate list assigns tracks by candidate ID; it can also hold each candidate's email.
- **Check-in.** Candidates enter their email twice. A listed candidate sees the list's address, partly hidden.
- **Results by email.** A receipt when the candidate submits; their result (marks per section, and shortlisted or not) when it's released; a correction if the outcome changes after that. No email mentions integrity, the verdict or a flag. Brevo or Resend over HTTP, with retries and a per-minute cap; locally, emails are written to `instance/outbox/`. **Emails** in the admin previews each kind, light and dark.
- **Releasing results.** Per drive: manual (a **Release results** page with a preview, or one session at a time), or automatic for clean results 30 minutes after submitting. A rejection that a proctoring flag is part of is never sent automatically, and Needs review is never sent until someone decides it. The session page lists every email with its status and **Send again**.
- **Figures per track.** The drive page shows candidates, average marks and the share shortlisted for each track, each with its own CSV. The sessions list has a Track column and filter, and the results CSV gains Email, Track, marks per section and the result email's status.
- **Candidates never see marks** on the exam page. The "Show candidates their marks when they submit" setting is gone; the done screen says where the result will be emailed.

Migration `0006` runs when the app starts and only adds tables and columns. Version 3 exams get one track and one section holding their questions, so their sessions and results stay as they were.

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
