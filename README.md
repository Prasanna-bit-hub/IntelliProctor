# IntelliProctor

Online exam proctoring that runs in the candidate's browser. It notices when someone looks away, picks up a phone or isn't alone, locks the exam when they leave it or open an AI side panel, saves one photo as evidence, and shows a reviewer a scored timeline of what happened.

The detection models run on the candidate's own device. Video and sound never leave it: the server only receives events and single JPEG snapshots, so it can run on a free web host.

> **What this is not.** Everything the browser reports can be bypassed by someone determined enough. IntelliProctor is a deterrent and an evidence tool, not a lockdown browser. See [Limitations](#limitations).

![Session review page: integrity 48 as a shield filled in red below the line, a FLAGGED stamp, 60% marks, Not eligible, then what cost points and a timeline of events](docs/screenshots/session-detail.png)

## What it looks like

| Candidate check-in | Exam, with a gentle reminder |
| --- | --- |
| ![Check-in form beside a notice of what is monitored and kept](docs/screenshots/check-in.png) | ![Exam question with a timer, a “Proctoring active” marker instead of a camera preview, the answer sheet, and a highlighter-yellow reminder: Please keep your eyes on the screen](docs/screenshots/exam.png) |

![Admin list of sessions with an emergency request waiting, then each candidate’s status, attempt, events, integrity, verdict, marks and outcome](docs/screenshots/sessions.png)

The colours mean something. Ink is data, red pen is a problem, and highlighter means a person should look. Each also has a symbol and a word, so nothing depends on seeing colour.

![The ten controls in use: switches, hold to confirm, buttons that lean toward the pointer, gliding tabs, a loading card, a button that becomes a progress bar, a menu, a search, a slider and the integrity shield](docs/screenshots/components.gif)

Admins can try each control at `/admin/components`. If your device asks for reduced motion, they skip the movement. The names in these pictures are invented.

## How it works

```mermaid
flowchart LR
  subgraph browser["Candidate's browser"]
    cam["Camera and microphone"] --> det["Detectors<br/>MediaPipe face landmarks<br/>YOLOv8n and SFace in a worker<br/>Web Audio"]
    page["Tab, fullscreen, copy, right-click"] --> rules
    det --> rules["Rule engine<br/>persistence, cooldown, one event per incident"]
    rules --> queue["Upload queue with retry"]
  end
  subgraph server["Flask server"]
    api["Candidate API"] --> score["compute_score()"]
    score --> dash["Admin dashboard"]
    score --> pdf["PDF report"]
  end
  queue -- "events, JPEG snapshots, face embeddings" --> api
  api --> db[("SQLite or Postgres")]
  api --> store[("uploads folder or private bucket")]
  dash -- "live updates over WebSocket" --> admin["Admin's browser"]
  pdf --> admin
```

1. The candidate checks in with their email (typed twice), picks the role they're applying for if the drive lets them, agrees to a notice of what is monitored and kept, and passes a camera, microphone and lighting check.
2. They prove they're a live person (blink twice, turn left, then right) and their face is saved as the reference for the rest of the exam. See [Identity check](#identity-check).
   On a drive with the ID check, they then photograph their ID close up and holding it beside their face. See [ID document check](#id-document-check).
3. Three seconds of looking at a dot records their normal head position, so "looking away" is measured from where they actually sit.
4. During the exam a rule has to hold for a set time before it counts. Looking away for five seconds produces one event with a duration and one photo, not five alerts. The candidate sees a "Proctoring active" marker instead of their camera, so the edges of the frame aren't on show; the preview is only there during the setup check.
   Leaving the exam, or opening a panel beside or over it, locks it at once. Each drive chooses whether one brief exit is forgiven. See [Exam lock](#exam-lock).
5. Each candidate gets their own draw of questions from their track's sections, and sees one question at a time. A timed section has its own clock, which starts when the candidate opens it, and a section can limit the time for each question. See [How questions are shown](#how-questions-are-shown). Answers are saved as the candidate picks them, and the server marks the paper however the exam ends. The answer key never leaves the server.
6. If integrity keeps falling, the candidate is warned twice, and then the server ends the exam. The candidate can ask a reviewer to let them continue.
7. The admin sees events arrive live, and can read the timeline, check each answer, change the verdict or the outcome with a note, and download a PDF or a CSV of the drive's results.
8. The candidate gets a receipt by email when they submit, and their result (marks, and shortlisted or not) when it's released. See [Results by email](#results-by-email).

Every threshold, cooldown and point value is in [`rules.json`](intelliproctor/rules.json), which the browser and the server both read.

| Event | Severity | Counts after | Most points lost per event |
| --- | --- | --- | --- |
| No face visible | High | 3 s | 20 |
| More than one face, or more than one person | High | 2 s | 20 |
| Phone detected | High | 1 s | 15 |
| Looking away, head turned, head down | Medium | 2 s | 10 |
| Repeated long looks at one spot off the screen | Medium | 3 looks of 3 s within 3 minutes | 5 |
| Developer tools suspected | Medium | 1 s | 10 |
| Copy, paste or print attempt | Medium | at once | 4 |
| Someone else tries to check in with this candidate's ID | High | at once | 0 |
| Talking, speech-like audio | Low | 2 s | 5 |
| Right-click attempt | Low | at once | 1 |

What locks the exam costs points once per lock, and [signals that cost nothing](#signals-that-cost-nothing) are only there for the reviewer.

A session starts at 100 and loses points for each event by severity and length. 90 and above is clean, 70 to 89 needs review, below 70 is flagged. One function, `compute_score()`, produces the number on the dashboard, in live updates and in the PDF.

Marks and integrity together decide the outcome, in [`outcome.py`](intelliproctor/outcome.py), checked in this order:

| Outcome | When |
| --- | --- |
| ✕ Not eligible | Below the track's pass mark or a section's cut-off, or the verdict is flagged, or the exam was ended automatically |
| ◆ Needs review | Passed, but the verdict is review, or integrity is below the exam's minimum (70 unless you change it), or the exam was locked, or something was recorded that a person should look at |
| ✓ Eligible | Passed, integrity at or above the minimum, and the verdict is clean |

A reviewer can set a different outcome once the exam has ended. They must add a note, and the page, the PDF and the CSV show who changed it and when. The calculated outcome stays visible next to theirs. Candidates never see marks or an outcome on the exam page; the result comes by email, and never mentions integrity, the verdict or flags.

### Drives, tracks and questions

A drive is one recruitment exam with one code, such as a campus drive. Under **Drives** in the admin:

- **Tracks** are the roles a drive offers, such as Frontend Developer. Each has its own pass mark and its own sections. A new drive starts with eight common tracks holding placeholder questions; delete the ones you don't need and replace the placeholders. A track with no questions of its own shows “0 questions: import a file to enable”, and can't be offered until it has some.
- **Sections** draw a set number of questions for each candidate, can draw from another track's section (one Aptitude bank for every role), can have a cut-off, and can have a time limit. The builder shows each pool's size next to the number drawn, and warns when the pool is under 3× the draw.
- **Topic spread.** A draw is spread across the pool's topics, so a bank with 379 JavaScript puzzles and 25 React questions still gives every candidate a mixed paper. By default each topic gives the same number, as far as its size allows (round-robin, random inside each topic). In the section you can fix a topic's count (0 leaves it out), cap how many any other topic gives, and set a difficulty mix such as 50% medium, 40% hard and 10% expert; the topic counts come first and the mix is met as closely as they allow. The section shows what each paper gets. Each candidate keeps the same paper on every reload.
- **Questions** have one right answer or several (with optional part marks), optional negative marks, a picture, a topic, a difficulty (easy, medium, hard or expert), and code. Put code between lines of three backticks, or on lines of its own: lines that look like code or table rows are shown as code, with their indentation, and sentences as text. **Import questions** takes a CSV or Excel file and shows every row's problems before anything is saved. A drive with more than 500 questions lists each pool 50 at a time, with filters for topic, status and text or ID.
- **Who sits what**: candidates pick their track from the drive's offered tracks, or the drive's candidate list assigns one by candidate ID. The candidate list can also hold each candidate's email, which then wins over the one they type.

Once anyone has checked in, a drive's sections, questions and code are fixed, so every candidate is marked against the same paper.

#### Importing a question bank

Import takes the template's columns (**Download template**) or a question bank file's: `ID, Track, Topic, Difficulty, Question, Option A–D, Correct Option, Correct Answer, Explanation, Source`, in UTF-8. In a question bank file:

- “Technical Test”, “Aptitude Test” and “Full Stack Developer” go to Technical (General), Aptitude and Full-Stack Developer; other track names must match the drive's. Questions go in the track's own section, replacing its placeholders.
- A row whose Correct Option letter doesn't hold its Correct Answer is rejected, and nothing in the file is saved until it's fixed.
- `ID` (such as `TECH-0001`) is the question's own. Importing the file again updates the questions by ID instead of adding them twice. A question of the same section whose ID is no longer in the file is marked inactive: it isn't drawn any more but stays on the papers that used it, and comes back if a later file has it again. Questions you wrote in the admin page aren't touched.
- `Explanation` and `Source` are for admins only. No candidate page, response or email has them.

Several files at once, from the command line, with a report of rows per track, topic and difficulty and of every rejected row:

```powershell
.\venv\Scripts\python.exe -m flask --app app import-questions CAMPUS-1 "docs\Question Bank\01_MCQ_Technical_Test.csv" "docs\Question Bank\02_MCQ_Aptitude_Test.csv" --stop-offering-empty
```

`--create "Campus drive"` makes the drive first, `--dry-run` saves nothing, and `--stop-offering-empty` turns off the tracks that still have no questions. Like the page, it needs a drive nobody has checked in to yet; after that, duplicate the drive and import into the copy.

### Attempts, blocks and retakes

A candidate is their ID in one drive. `demo-2041` and `DEMO-2041 ` are the same candidate; the name is only shown. The server decides who may check in, in [`access.py`](intelliproctor/access.py), and the first rule that applies wins:

| Situation | What happens | What the candidate sees |
| --- | --- | --- |
| The ID is in an exam now | Refused. A high event goes on that exam and every reviewer is alerted, since it may be impersonation. It costs no points, so a stranger can't lower anyone's score. | “This candidate ID is already in an exam.” |
| The same, from the browser that is taking it | They go back into their own exam, also after closing the tab | The setup check |
| A reviewer blocked the ID, or rejected its ID card | Refused, and noted on their last attempt | “You can't take this exam right now”, and a reference such as `IP-7F3A` |
| A reviewer granted another attempt | Let in, and the grant is used up | The normal check-in |
| The last attempt is flagged, or was ended by the system or a reviewer | Refused, and noted | The same screen as a blocked ID |
| The drive's attempts aren't used up | Let in as the next attempt | The normal check-in |
| They are used up | Refused, and noted | “You've already completed this exam.” |

A refused candidate is never told why. Reviewers find them by the reference with the sessions search. Someone who closed the page before the exam began hasn't used an attempt, and someone whose connection dropped with no attempts left waits for a reviewer.

Reviewers decide from the session page or the ⋯ menu, always with a note:

- **Unflag** sets the verdict to clean or review, and the outcome follows. If the attempt ended early they never finished, so it also gives them a fresh attempt; the dialog says so first. A submitted attempt only gets the new verdict.
- **Allow retake** gives one more attempt. **Resume** carries on with the one that stopped, and takes back a fresh attempt they haven't used.
- **Block** (held to confirm) stops the ID in this exam or in all of them, until **Unblock**.

The sessions list shows each attempt (“2 / 2”) and has a **Blocked** tab. The session page and the PDF list every attempt with links, and who decided what. Only the latest attempt's result is emailed and counted.

Two settings on each drive go with this: **Attempts for each candidate ID** (1 to 5) and **Roster only**, which lets in only IDs on the candidate list or with a roster photo. Without Roster only, someone who is blocked or out of attempts can check in by typing a different ID.

### Results by email

The candidate gets three kinds of email: a **receipt** when they submit, their **result** when it's released, and a **correction** if the outcome changes after the result went out. You can see each one under **Emails** in the admin.

Each drive has a release policy:

- **Manual** (the default): open **Release results** on the drive page. Ready results are ticked; a candidate who isn't eligible partly because of a proctoring flag isn't, and is marked so you check first. Preview any email, then send. You can also release one session from its page.
- **Automatic for clean results**: a result goes out by itself `RESULT_AUTO_RELEASE_MINUTES` (30) after the candidate submits, but only when nothing needs a person: verdict clean, no identity issue, no reviewer change, and an outcome of Eligible or Not eligible on marks. Everything else waits for you. A rejection that a proctoring flag is part of is never sent automatically.

Results marked Needs review can't be released until someone decides them. If a released result's outcome changes, the candidate gets a correction; if it changes before the email has gone, the email is updated instead, or held back while the outcome is Needs review. Every release, correction and resend is in the session's log, and the session page shows each email's status with **Send again**.

Emails go through Mailjet, Brevo or Resend over their HTTP API, from one background thread, with retries (1, 5, 30 and 120 minutes) and a per-minute cap. Addresses at reserved test domains, such as `example.com`, are never handed to a provider. If sending stops working, the admin pages show a banner.

### Exam lock

A browser's AI side panel (Copilot in Edge, Gemini in Chrome, Comet's assistant, Leo in Brave) sits beside the page, where the page can't see it. What the page can see is that it became narrower, lost focus, was hidden, or left fullscreen. Any of those locks the exam.

**This is not full protection.** It catches the panels and habits it was built for. [What it can't see](docs/exam-lock-checklist.md#what-it-cant-see) is listed with the checks to run in each browser before you rely on it.

**Before the start.** **Start exam** stays off until the page is in fullscreen, fills the screen (browser zoom is allowed for), and has nothing covering it. The page lists what locks the exam, and says what this drive does about it.

| What locks it | When | Points |
| --- | --- | --- |
| Another tab, or the window minimised or covered | At once | 4.5 |
| Leaving fullscreen | At once | 1 |
| Another window, app or browser panel gets the focus | Still so after 0.5 s | 4.5 |
| The page gets more than 5% narrower | Still so after 0.5 s | 4.5 |
| Something added to the page, such as an extension's panel, covers 10% of it or more | Still so after 0.5 s | 4.5 |
| A phone in 4 camera frames in a row, at 65% certainty or more | About 2 s | 0, on top of **Phone detected** |
| Reloading or closing the page, or opening the exam somewhere else | At once | 1 |
| No word from the page (a lost connection) | After a minute | 0 |

While it's locked:

- The questions are gone from the page, and the server refuses to send questions or take answers, from any tab or browser. Saved answers are kept.
- The clock stops. The time until the candidate is back in the exam is added to their deadline.
- A reload, another browser or checking in again leads back to the locked page.

**The lock mode.** Under **When a candidate leaves the exam**, each drive has one of three:

| Mode | What a lock does |
| --- | --- |
| **Strict** | Every lock waits for an admin. For high-stakes drives. |
| **Grace** (every drive, unless you change it) | One brief exit in each exam is forgiven. Every other lock waits for an admin. |
| **Flag only** | Nothing locks. Each one is recorded as a high event with a photo (a reload or a lost connection has none), and a pass always needs a review. For practice drives. The automatic end for low integrity still applies, unless you set that to Never. |

Changing the mode applies to the next lock, also for candidates who are in the exam. If there are any, the page asks first. Every lock keeps the mode it happened under.

**A brief exit** is a reload, another tab, window or app, leaving fullscreen, or a lost connection. The candidate sees “You left the exam for a moment” with a button back to fullscreen, and goes on by themselves if the page passes the check from before the start within 8 seconds. After a reload the camera check follows, with the clock still stopped. A brief exit costs 3 points instead of what the reason costs, and a pass needs a review. A side panel, something over the page and a phone are never forgiven, and neither is a second exit.

The server measures the time, from when the page left to when it passed the check, and compares the page with its size at the start. The page can't send a duration. For a lost connection, the 8 seconds start when the exam locks, a minute after the last contact.

**Admins** get a notice, a count on the Sessions link, and a **Locked exams** panel: the longest wait first, with the reason, a running clock, a photo and how often it happened before. **Unlock** lets the candidate back in, once they're in fullscreen and pass the check from before the start. **End exam** marks the answers saved so far. Both are recorded with who did it and when. A passed exam that was locked always needs a review.

Brief exits aren't in the panel. They're a count in the sessions list and on the session's timeline. The session page and the PDF list every lock, with the mode, the time away, and who settled it and when.

**A network outage** locks many exams at once. When 5 or more in one drive lose contact or reload within a minute, the panel shows “Possible network outage” with **Unlock all of these**. It needs a note and has to be held, and it leaves exams that locked for another reason alone. If a page reports a side panel once it's back online, that becomes the reason, and an exam that was already unlocked locks again. Each candidate still has to pass the check.

Once a lock waits, only a signed-in admin can lift it. The server checks that on every request, and the candidate's page can only ask whether its exit was brief. In the database, row-level security is on for every table with no policies, so Supabase's public API can't read or change a lock.

The page sends a heartbeat every 15 seconds. After a minute of silence the server locks the exam itself. The clock runs until then, so cutting the connection gains no time.

### How questions are shown

Copying a question into an AI assistant should take effort, so:

- The server sends one question at a time, when the candidate opens it, and never the answer key. Every question therefore needs a connection to open.
- Questions, options and pictures are drawn on canvases. Their words are never in the page's text, labels or attributes, so an assistant that reads the page finds none.
- The candidate's ID and the session's are printed faintly behind each question, so a photo of the screen shows whose it is.
- Copy, cut, selecting, dragging, right-click and printing do nothing. New drives shuffle questions and options.
- A section can have a **Time per question**. The clock starts when the question is opened and can't be restarted; the server refuses later answers.

Someone can still read the questions out of the network traffic, or give an assistant a screenshot.

**Screen readers can't read a canvas.** Give those candidates the text version: on the drive's page under **Text version**, by candidate ID, or during the exam from the session page's menu, **Show questions as text**. Candidates are told to ask before they start. The text version has none of the canvas protection.

### Signals that cost nothing

These go on the candidate's timeline for a reviewer to weigh. None of them locks the exam or costs points. The ones marked ◆ hold a pass for review.

| Signal | What it means |
| --- | --- |
| Added to the page | An extension put something small or hidden on the page. Password managers and grammar checkers do this too. |
| Lost focus for a moment | The focus came back before the exam had to lock. |
| AI browser | The browser said at check-in that it's a known AI browser. Many say they're Chrome, so its absence proves nothing. |
| ◆ Fast on a hard question | At least two hard or expert questions were answered in less time than it takes to read them plus 5 seconds. |
| ◆ Answers at a steady pace | At least 8 answers took nearly the same time each. |

The timeline also shows which question was on screen, and each event says which question it happened on. **Answers and device** shows the time spent on each question.

The limits for all of this are in [`rules.json`](intelliproctor/rules.json) under `lock`, `heartbeat`, `grace`, `outage`, `looks`, `answers` and `ai_browsers`. `grace`, `outage`, `answers` and `ai_browsers` aren't sent to the candidate's page.

### Warnings, the automatic end, and emergency resume

The server keeps the score and decides every step, in [`ladder.py`](intelliproctor/ladder.py). The candidate's page never sees the score, only what to show.

| Integrity | What happens |
| --- | --- |
| Below 70 | A notice: "The proctoring system has noticed several problems." |
| Below 60 | A final warning the candidate must acknowledge: one more serious issue ends the exam. |
| Below the exam's limit (50 unless you change it, 0 to 59) | The exam ends at once. Answers saved so far are marked, the verdict is flagged, and reviewers are told live. |

The exam only ends on a further fall after the final warning, and at least 10 seconds after it, so one sudden drop gives a warning before it gives an end. Open events are re-sent every 15 seconds with their length so far, so a long problem counts while it is still going on.

When the server ends an exam, or the candidate's page stops responding for too long, the candidate sees "Your exam has been stopped" and a **Report an emergency** button. They write what happened (up to 300 characters) and the page waits for a reviewer, also after a reload. Reviewers get a count on the Sessions link, a notice, and an **Emergency requests** panel above the sessions list with the reason, the score, and the events just before the stop.

- **Resume** (a note is optional). The candidate redoes the camera check and calibration, then continues with their saved answers. The time the exam was stopped isn't counted, and from then on the exam ends 15 points lower (50, then 35, then 20). The final warning shows again.
- **Decline** (a note is required). The candidate sees the note, and can ask again if they have requests left.

Each candidate can ask three times and be resumed as often as the exam's "Emergency resumes per candidate" allows (1 unless you change it). After that the button is gone. A reviewer can also resume any session that ended early, including one they ended, from its page. Every warning, stop, request and decision is listed under **Warnings and decisions** on the session page and in the PDF, with who did it and when, and marked on the timeline.

The results CSV (Exams, then an exam, then **Download results (CSV)**) has one row per attempt: name, ID, which attempt, marks, percent, pass or fail, integrity, verdict, outcome and who set it, status, resumes, and start and end times in your time zone. Cells that a spreadsheet would run as a formula are prefixed with `'`.

### Identity check

> **Face matching helps a reviewer; it isn't proof of identity.** It can be wrong in both directions, especially in poor light, and someone determined can get around it. A flag means "look at these photos", not "this person cheated".

After the setup check, the candidate does a short **liveness check**: blink twice, turn their head to the left, then to the right, then look back at the screen. MediaPipe's blink and head-angle readings show it's a moving person, not a printed photo or a phone held up to the camera. They get three tries; after that their check-in photo is still taken, and the session page says liveness wasn't passed so a reviewer can compare the photos by hand.

Then the page takes three good frames (face-on, eyes open, close enough), turns each into a face **embedding** (128 numbers) with [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface), and sends them to the server, which averages them into the **reference**. It keeps one check-in photo, and optionally a photo of the candidate holding their college ID. Nobody reads the ID automatically; it's there for the reviewer.

During the exam the page sends a new embedding every 45 seconds, and also right after the face comes back from a "No face" gap, after "More than one person", and after a resume or a reload. Frames where the head is turned more than 25° or the face is too small are skipped and retried within 15 seconds. **The server decides**: it holds the reference and the threshold, computes the similarity, and only raises **Identity mismatch** (high, with a photo) after two failures in a row. A confirmed mismatch flags the session, so the outcome becomes Not eligible unless a reviewer overrides it.

**Roster photos.** On an exam's page, under **Roster photos**, you can add a reference photo per candidate ID, one at a time or many at once (photos named `<candidate_id>.jpg`, or a ZIP of them). The face is found and measured in your browser; the server keeps a crop of the face and its embedding. When a candidate with a roster photo checks in, their face must match it, or the session gets **Check-in face doesn't match roster photo** (high) and the session page shows both photos side by side. **Without a roster photo, the check can only show that the same person took the whole exam, not who they are**, and the session page says exactly that.

The session page has an **Identity** card with the roster, check-in and ID photos, the liveness result, and a graph of similarity over the exam with mismatches marked. The sessions list has an Identity column (✓ same person throughout, ⚠ needs a look, – not checked), and the PDF and the CSV have the same.

**Tuning.** `IDENTITY_THRESHOLD` (default 0.363, SFace's published cosine threshold) is how similar two faces must be to count as the same person. Raising it catches more impostors and wrongly rejects more real candidates. To measure it on your own people, put a few photos of each person in their own folder and run:

```powershell
.\venv\Scripts\python.exe scripts\identity_eval.py path\to\photos
```

It needs OpenCV, which the app doesn't: install it with `.\venv\Scripts\pip.exe install -r requirements-eval.txt`. It uses the YuNet face detector that ships with the app (233 KB, MIT), checking its fingerprint. It reports false rejects (the same person not matching) and false matches (two people matching) at your threshold and at others around it. It never prints embeddings, and your photos stay on your computer.

### ID document check

The identity check shows the same person took the whole exam. The ID check is about whether it's the **right** person: the face on their ID against the face that checked in. It's a step of its own after the face check-in, on by default for new drives and off for drives from before it existed (the sample exam included). Turn it on, choose the IDs you accept, and set what happens on a mismatch under **Settings > ID check** on a drive's page.

1. **The candidate chooses their ID.** College ID card comes first; Aadhaar, driving licence, PAN card and passport sit under "No college ID with you?". For **Aadhaar** the page shows a card with the first 8 digits covered and asks the candidate to cover theirs with a finger or a slip of paper, or to show a masked Aadhaar from UIDAI's myAadhaar site, and to tick "My Aadhaar number is masked". The full number is never captured on purpose; if a photo shows it anyway, see below.
2. **They photograph it close up**, inside a card-shaped guide, **from the camera only**: there's no way to upload a file, so nobody can send a scan of someone else's ID. Before a photo is sent, the browser checks it's sharp, free of glare, shows a face, and is close enough, and says what to fix ("Too blurry: hold the card still").
3. **They hold it beside their face** in one frame. This shows they have the card with them now: the page needs two faces, and the server checks that the one beside the card is the face that checked in.
4. **The server compares** the face on the card with the checked-in face, in three bands:
   - **Match** (`ID_MATCH_THRESHOLD`, 0.30 or more): they carry on.
   - **Weak** (`ID_WEAK_THRESHOLD`, from 0.20): they carry on, and the session gets **ID check needs review** (medium, no points lost) and a place on the **ID checks** page.
   - **No match after 3 tries**, or no face readable on the card: the drive's policy decides. **Wait for a reviewer** (the default): the candidate waits on a "Verifying your ID" screen until a reviewer approves or rejects them on the **ID checks** page; if nobody decides within the drive's time limit (10 minutes by default), they carry on, flagged, so nobody loses their exam because a reviewer was away. **Carry on, flagged**: they carry on with **ID mismatch** (high, which flags the session).

   ID photos are small, old and often glary, which is why these bands sit below the 0.363 used for live faces. **They're starting values, not measurements.** Measure them before a real drive, with the card and live photos of 15 to 20 people who agree to it, taken on the webcams the drive will use:

   ```powershell
   .\venv\Scripts\python.exe scripts\identity_eval.py --id path\to\id-photos
   ```

   Each person gets a folder with a `card` folder (their ID held up to the webcam, cropped to the card) and a `live` folder (them at the webcam). The script runs the browser's photo checks on each card, then reports how many same-person and different-people pairs land in each band, a table of thresholds, and the bands your photos suggest. Set the ones you choose on Render.
5. **A roster photo outranks the card.** If the candidate's face doesn't match their roster photo, they go to a reviewer even if the card matched. If it does match, a card that doesn't match still lets them carry on, for review.

On the **ID checks** page (the number on the nav link counts what's waiting), each ID shows both ID photos, the check-in photo, the roster photo, the scores and why it's there. A reviewer can:

- **Approve**: a waiting candidate carries on.
- **Reject**, with a reason: the session ends, the outcome becomes Not eligible, and neither that candidate ID nor that card (its face) can check in to the drive again.
- **Ask to retake**: the candidate takes their ID photos again, with fresh tries.
- **Number visible: delete & ask retake** (Aadhaar): the photos are deleted at once, not at retention, and the candidate is asked for new ones with the number covered.

Every decision is logged with who made it and when, and shows on the session page, in the PDF and in the Identity column. If a candidate checks their face in again (after a reload, say), their ID is checked again against the new face.

**What this does and doesn't stop.** Live capture, the photo beside the face, the automatic match and a reviewer's decision make impersonation much harder. They don't make it impossible: a well-made fake ID with the impostor's own photo would pass the automatic match, and someone who changes the page's code in their browser can send made-up numbers. That's why roster photos (college records are harder to fake than a card) and a reviewer's eye on the photos matter. No text on the ID is read: compare the name yourself.

## Run it locally

You need Python 3.11 and a current Chrome or Edge. Node.js 22 is only needed for the browser engine's tests. These commands are for Windows PowerShell.

```powershell
git clone https://github.com/Prasanna-bit-hub/IntelliProctor.git
cd IntelliProctor
py -3.11 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Open `.env` and set `ADMIN_EMAIL` and `ADMIN_PASSWORD`. Then start the server:

```powershell
.\venv\Scripts\python.exe app.py
```

- Candidate: <http://127.0.0.1:5000>, exam code `DEMO-101`
- Admin: <http://127.0.0.1:5000/admin>. Set up and open drives under **Drives**.

Locally it uses SQLite in `instance/` and saves snapshots in `uploads/`. Both are ignored by git. Emails aren't sent locally: each one is written to `instance/outbox/` as an `.html` and a `.txt` file. **Emails** in the admin previews every kind, light and dark.

The database is brought up to date every time the server starts, so there is no separate migration step, locally or on Render. A version 2 database is recognised and upgraded in place, keeping its sessions. After changing `models.py`, write a migration with `.\venv\Scripts\python.exe scripts\db_revision.py "what changed"` and read it before committing. Migrations only ever add tables and columns, so the previous version keeps working while a deploy switches over.

Useful commands:

```powershell
.\venv\Scripts\python.exe scripts\seed_demo.py            # add demo sessions (--remove takes them out)
.\venv\Scripts\python.exe -m pytest                       # Python tests, plus the browser engine's tests
.\venv\Scripts\python.exe -m ruff check .
.\venv\Scripts\python.exe -m flask --app app cleanup-snapshots --dry-run
.\venv\Scripts\python.exe scripts\smoke_test.py http://127.0.0.1:5000
```

The last one walks a whole exam through a running server. It works against a deployed one too.

## Settings

All settings come from environment variables, or from `.env` during development.

| Variable | Needed in production | Meaning |
| --- | --- | --- |
| `APP_ENV` | yes | `production` turns on HTTPS-only cookies, removes the test pages, and requires `SECRET_KEY`. Default `development`. |
| `SECRET_KEY` | yes | Signs sessions and candidate tokens. The app won't start in production without it. |
| `DATABASE_URL` | yes | Postgres address. Empty means local SQLite. |
| `STORAGE_BACKEND` | yes | `supabase` for a private bucket, `local` for the `uploads/` folder. |
| `SUPABASE_URL` | yes | `https://<project-ref>.supabase.co` |
| `SUPABASE_SECRET_KEY` | yes | Server-side key, starts with `sb_secret_`. |
| `SUPABASE_BUCKET` | no | Default `snapshots`. |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | yes | The admin account. Created, or its password updated, at every start. |
| `EXAM_CODES` | no | Read once, on the first start with an empty database: `CODE=Name:minutes`, separated by commas. `DEMO-101` gets the five sample questions and opens; other codes start closed and empty. After that, drives are managed on the admin **Drives** page. |
| `EMAIL_PROVIDER` | yes | `mailjet` (what `render.yaml` sets), `brevo` (used in production if this is empty), `resend`, or `console` (the default locally: writes emails to a folder). |
| `EMAIL_API_KEY` | yes | The provider's API key. |
| `EMAIL_API_SECRET` | with Mailjet | Mailjet's secret key, also called the private API key. The other providers don't use it. |
| `EMAIL_FROM` | yes | The sender address, verified with the provider. |
| `EMAIL_FROM_NAME` | no | The sender name candidates see. Default `IntelliProctor`. |
| `EMAIL_MAX_PER_MINUTE` | no | Most emails sent in a minute. Default 30. Keep under the provider's own limit. |
| `EMAIL_OUTBOX_DIR` | no | Where `console` writes emails. Default `instance/outbox`. |
| `RESULT_AUTO_RELEASE_MINUTES` | no | How long after submitting an automatic drive sends a clean result. Default 30. |
| `RETENTION_DAYS` | no | Snapshots, identity photos, face embeddings and roster photos older than this are deleted. Default 30. |
| `IDENTITY_THRESHOLD` | no | Cosine similarity two faces need to count as the same person, 0.05 to 0.95. Default 0.363. See [Identity check](#identity-check). |
| `ID_MATCH_THRESHOLD` | no | Where the ID check's match band starts. Default 0.30. See [ID document check](#id-document-check). |
| `ID_WEAK_THRESHOLD` | no | Where its weak band starts; below it is no match. Default 0.20, and never above the match band. |
| `ID_RETENTION_DAYS` | no | ID photos are deleted this many days after the result is released, or after `RETENTION_DAYS` if it never is. Default 7. |
| `APP_ORIGIN` | custom domain only | The site's public address. On Render it is filled in for you. |
| `CLIENT_IP_HEADER` | behind Cloudflare | Header with the visitor's real address, used for rate limits. `render.yaml` sets it. |

## Deploy for free: Render and Supabase

The web service runs on Render. The database and the snapshots live in Supabase, because files on a free Render service disappear at every restart.

### 1. Push to GitHub

Push the repository. The workflow in `.github/workflows/ci.yml` checks it twice: once on SQLite, and once with Postgres and Gunicorn, the way production runs.

### 2. Create the Supabase project

1. At [supabase.com/dashboard](https://supabase.com/dashboard), create a project. Use **Generate a password** and save the password. Pick the region closest to your Render region (`render.yaml` uses Singapore).
2. Turn the **Data API** off, during setup or later under **Integrations > Data API**. This app doesn't use it. As a second safeguard the app switches on row-level security for its tables, with no policies, so nobody can read an exam or change a lock through that API. Don't add policies to these tables.
3. Open **Storage > New bucket**. Name it `snapshots` and leave **Public bucket** off.
4. Collect three values:
   - **Connect > Session pooler**: the address with port 5432. Replace `[YOUR-PASSWORD]`. This is `DATABASE_URL`. The direct connection won't work, because it needs IPv6 and Render doesn't have it.
   - **Connect**, or the project settings: the project URL. This is `SUPABASE_URL`.
   - **Settings > API Keys**: a secret key, starting with `sb_secret_`. This is `SUPABASE_SECRET_KEY`.

### 3. Set up email with Mailjet

Mailjet's free plan sends 200 emails a day and 6,000 a month. Each candidate gets a receipt and a result, so that covers about 100 candidates if both go out on the same day.

1. Create an account at [mailjet.com](https://www.mailjet.com).
2. On the [sender domains and addresses page](https://app.mailjet.com/account/sender), add the address results will come from, then open the activation email Mailjet sends to it and select the link. This address is `EMAIL_FROM`. A domain you control is best: add it there too and set the DNS records Mailjet gives you (SPF and DKIM), so results don't land in spam. Free webmail addresses such as Gmail are often treated as spam when sent through another service.
3. Under **Account Settings > API Keys**, copy both keys. The public API key is `EMAIL_API_KEY`. The private one, shown when you select the eye icon, is `EMAIL_API_SECRET`.

To use Brevo or Resend instead, set `EMAIL_PROVIDER` to `brevo` or `resend` and `EMAIL_API_KEY` to that provider's key, and leave `EMAIL_API_SECRET` empty.

**If the service is already on Render**, Render doesn't ask for `EMAIL_API_SECRET`, because it only does that when it first creates a service. Before you deploy this change, open the service's **Environment** page, add `EMAIL_API_SECRET`, and replace `EMAIL_API_KEY` with Mailjet's. Until both are right, emails wait in the queue and the admin pages say so.

### 4. Create the Render service

1. At [dashboard.render.com](https://dashboard.render.com), choose **New > Blueprint**, connect the repository and pick the branch. Render reads [`render.yaml`](render.yaml).
2. Fill in the values it asks for: `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `EMAIL_API_KEY`, `EMAIL_API_SECRET`, `EMAIL_FROM`, `EMAIL_FROM_NAME` and, optionally, `EXAM_CODES`. `EMAIL_PROVIDER` is already `mailjet`.
3. Choose **Deploy Blueprint**. The first build takes a few minutes.

### 5. Check it

```powershell
.\venv\Scripts\python.exe scripts\smoke_test.py https://your-app.onrender.com --exam-code DEMO-101
```

This checks in as "Smoke test", sends an event with a snapshot and submits. Its receipt goes to a reserved test address, so nothing is sent. Then do it for real, with your own email address: open the site on another laptop, take an exam, and watch the dashboard. Then go through the [exam lock checks](docs/exam-lock-checklist.md) in each browser your candidates may use.

### What free hosting means in practice

- Render stops the service after 15 minutes without visitors. The next visit waits about a minute. Open the site before an exam starts.
- A first visit downloads about 26 MB of models from the server, and Render includes 5 GB a month. That's roughly 190 new candidates. Later visits use the browser's cache.
- Supabase pauses a free project after about a week with little activity. Resume it from its dashboard. Until then the site won't start.

## Privacy

The site says this to candidates on a public page, `/privacy`, which check-in and every email link to. Its numbers follow `RETENTION_DAYS` and `ID_RETENTION_DAYS`. The emails take its address from `APP_ORIGIN`, which Render fills in; without one they leave the link out.

- Candidates see what is watched, what is saved, why, and for how long, and must agree before the camera starts.
- Audio is measured on the device and never recorded or sent. Video isn't recorded either; an event saves one still photo.
- Snapshots are private. Only a signed-in admin can open them. In production that is through a link that expires after five minutes.
- Snapshots are deleted after `RETENTION_DAYS`. This runs when the server starts, from a button on the dashboard, and from the `cleanup-snapshots` command. Deleting a session deletes its snapshots.
- **Face data is biometric.** The consent notice says the face is compared with the check-in photo, and what is kept. Embeddings are stored only on the server, never in a URL, a log or the browser's storage, and no API response contains them. Check-in, ID and roster photos and embeddings are deleted under the same `RETENTION_DAYS` rule; the similarity scores stay, so the graph still reads. Deleting a session or an exam deletes its face data.
- **How the exam was taken** is kept with the session: when each question was open and answered, the page's size when it locked, the browser's name, and the names of elements an extension added to the page (never what they contain). The consent notice says so.
- Candidates are never shown a score. The flags are meant to help a person review, not to decide on their own.
- **ID photos** are admin-only, in the same private storage as snapshots, and never reach the candidate's page, an email, a CSV or the PDF. They and the card's face data are deleted `ID_RETENTION_DAYS` (7) after the result is released, or after `RETENTION_DAYS` if it never is, and an Aadhaar photo that shows the number can be deleted at once. Nothing on the ID is read and no document number is stored. The consent notice says all this before the camera starts.
- **Question explanations and sources** are admin-only. Candidates get each question's text, options and marks, never its answer, explanation, source, topic or difficulty.
- Emails hold the candidate's name, the drive, their track, their marks and whether they're shortlisted. Never integrity, the verdict or a flag. The content of each email is kept with the session, so you can see what was sent, and is deleted with it.

- **Blocked IDs** outlive the sessions they came from: the ID, the reason, who blocked it and when are kept until someone unblocks it or the drive is deleted.
- While an exam is going on, the candidate's browser keeps the exam's access token so they can come back after closing the tab. It's removed when the exam ends.

You are responsible for having a lawful basis to proctor people where you are. The page isn't a complete legal notice: it doesn't name your organisation, give a contact address, state a lawful basis, or list the services you use, such as Render, Supabase and your email provider. Add what your law asks for in `templates/candidate/privacy.html`.

## Limitations

- **The exam lock doesn't stop every assistant.** A panel that floats over the page without taking focus, a desktop app that takes screenshots, an assistant that opens nothing, a second device out of view, and a page the candidate has tampered with can all go unseen. [The full list](docs/exam-lock-checklist.md#what-it-cant-see) is with the checks.
- **Locks can be false alarms.** A notification that takes the focus, or a phone-shaped object held up to the camera, locks the exam too. Someone has to be there to unlock while an exam runs, unless the drive only flags.
- **A brief exit can be misused.** In Grace, a candidate gets one exit of a few seconds, and a page that someone has tampered with can call a side panel a reload. The page's size on return is checked, but the page measures it. Use Strict where that matters.
- **Browser signals can be bypassed.** A candidate who controls their browser can fake events, use a virtual camera, or use a second device out of view. Missing events don't prove that nothing happened.
- **Detection makes mistakes.** Poor light, glasses, unusual camera angles and slow devices cause both false alarms and misses. Look at the snapshot before acting on a flag.
- **It hasn't been tested for bias.** Accuracy across skin tones, head coverings and disabilities hasn't been measured here. People who move or look around because of a disability may be flagged more often. Face recognition is known to be less accurate for some groups; measure it on your own candidates with `scripts/identity_eval.py` before relying on it.
- **Attempts are counted by candidate ID.** On a drive without Roster only, a different ID is a different person.
- **The ID check can be fooled** by a good fake ID with the impostor's own photo, and its bands aren't measured until you measure them. See [ID document check](#id-document-check).
- **Laptop webcams focus poorly up close**, so some candidates will struggle to get a sharp photo of their card. They can send it for a person to check after three tries.
- **Liveness stops photos, not deepfakes.** A virtual camera playing a video of someone else blinking and turning can pass it.
- **Developer tools are only guessed at**, from the window size.
- **A computer is required.** Phones and tablets can't stay in fullscreen, so they're turned away at check-in.
- **Answer patterns are hints.** A lucky guess or a well-prepared candidate looks the same as a copied answer.
- **Multiple choice only.** Each question has 2 to 6 options and one right answer or several. Answers are saved as the candidate chooses them, so a session that ends early is marked on what was saved.
- **Email can be late or lost.** A provider can delay, bounce or spam-filter an email, and free plans have a daily limit: 200 with Mailjet, 300 with Brevo. The session page shows each email's status; send it again from there.
- **One server process.** Live updates and rate limits are kept in memory, so it can't be scaled to several workers without adding a message queue.
- **PDF names.** The report's fonts cover Latin scripts. For other names it says so and prints the candidate ID.

## Project layout

```
app.py                     entry point
intelliproctor/
  api.py                   candidate API: sessions, events, snapshots
  admin.py                 admin pages and API
  scoring.py, rules.json   the one score function and the rules it reads
  exams.py, grading.py     drives, each candidate's paper, and marking
  tracks.py                tracks and sections, and the questions each section draws
  draws.py                 how a section's draw is spread across topics and difficulties
  section_clock.py         timed sections
  question_clock.py        one question at a time: its time limit and the time spent on it
  text_version.py          who gets questions as text instead of pictures
  exam_lock.py             locking the exam: the modes, brief exits, outages, an admin's decision
  heartbeats.py            noticing an exam page that has gone quiet
  ai_browsers.py           recording a browser that says it's an AI browser
  answer_patterns.py       fast answers to hard questions, and a steady pace
  event_text.py            what each event's details say, for the pages and the PDF
  question_bank.py         question import and export
  candidate_list.py        the drive's candidate list: tracks and emails by candidate ID
  mail.py                  the email queue and the providers (Mailjet, Brevo, Resend, console)
  email_content.py         what each email says; templates/email/ lays them out
  results.py               releasing results, corrections, figures per track
  access.py                who may check in: attempts, blocks, unflagging and retakes
  outcome.py               eligibility: the one outcome function
  ladder.py, resume.py     warnings, the automatic end, and emergency resume
  audit.py                 the warnings-and-decisions log
  export.py                results CSV
  report.py                PDF report
  identity.py              face matching: liveness, reference, checks, roster photos
  id_verification.py       the ID document check: bands, waiting, decisions, retention
  id_admin.py              the ID checks page and its decisions
  storage.py               local folder or Supabase bucket
  static/js/ui/            the ten interactions, shown on /admin/components
  static/js/detectors/     face, object, audio and browser-event detectors
  static/js/engine/        rule engine, when to lock, repeated looks (no DOM, tested under Node)
  static/models/           models the browser downloads
scripts/                   demo data, smoke test, YOLO export, identity_eval.py
tests/                     pytest, plus tests/js for the engine
```

The YOLO model is exported with `scripts/export_yolo.py`, which needs `requirements-ml.txt`. You only need that to change the model.

## Licences

- YOLOv8n is from [Ultralytics](https://github.com/ultralytics/ultralytics) under AGPL-3.0, which also applies to network use. Read it before using this project commercially or in a closed-source product.
- The SFace face recognition model is from the [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) under Apache 2.0; its licence is next to it in `static/models/`. YuNet, which only `scripts/identity_eval.py` downloads, is MIT.
- MediaPipe is Apache 2.0. ONNX Runtime Web, Chart.js and Socket.IO are MIT.
- Big Shoulders Display, Instrument Sans, JetBrains Mono and Kalam are under the SIL Open Font License; each licence is next to its font.

What changed since version 1, bug by bug, is in [CHANGELOG.md](CHANGELOG.md).

Developed by Prasanna B.
