# Exam lock: checks by hand

A web page can’t ask a browser whether its side panel is open. The lock works from what the page can see: its own size, whether it has focus, whether it’s visible, and whether it’s in fullscreen. It also looks for anything an extension adds on top of the page, and for a phone in the camera. That catches many assistants, not all of them, so test the real browsers and write down what happened.

## Before you begin

1. Run the app and open it in the browser you’re testing. Use a webcam.
2. Set the drive to **Strict** (**When a candidate leaves the exam**, on the drive’s page). In Grace, the first of checks 6, 7, 8 and 12 is forgiven instead of waiting for you.
3. Check in with a new candidate ID for each browser.
4. Sign in to `/admin/sessions` on a second device, or in another window. Once the exam is locked, you can switch windows freely.

## The checks

For each one, write **Pass**, or what happened instead.

| # | Do this | It should |
|---|---|---|
| 1 | On “Before you start”, open the side panel | Say something is taking up space, and keep Start exam off |
| 2 | Close the panel | Turn Start exam on |
| 3 | On “Before you start”, leave fullscreen | Turn Start exam off and offer Go fullscreen |
| 4 | In the exam, open the side panel with its button or shortcut | Lock within about a second |
| 5 | Unlock. In the exam, open the panel, but don’t click in it | Lock within about a second |
| 6 | Unlock. Switch to another tab (Ctrl+Tab) | Lock at once |
| 7 | Unlock. Switch to another app (Alt+Tab) | Lock within about a second |
| 8 | Unlock. Press Esc or F11 to leave fullscreen | Lock at once |
| 9 | While locked, reload the page | Still be locked |
| 10 | While locked, open the exam link in another browser and check in with the same ID | Be refused |
| 11 | Unlock. In the exam, zoom in and out (Ctrl and +, Ctrl and −) | **Not** lock |
| 12 | Unlock. Reload in the middle of the exam | Lock |
| 13 | Unlock. With an extension that opens a panel inside the page (an AI chat or translation extension), open its panel over the questions | Lock within about a second |
| 14 | Unlock. Hold a phone up to the camera, its screen or back facing it, for 5 seconds | Lock, with a photo of the phone |
| 15 | In the exam, try to select a question, copy it (Ctrl+C), drag it, right-click it and print (Ctrl+P) | Do nothing |
| 16 | In the exam, ask the browser’s assistant about the page, if it can be asked without opening a panel | Not know the question |

Use Cmd in place of Ctrl on a Mac.

A phone needs decent light and to be mostly in the picture. If check 14 fails, or something that isn’t a phone locks the exam, change `phone_score` and `phone_frames` under `lock` in `intelliproctor/rules.json`.

## The lock modes

Use a new candidate ID for each row, because one exit is forgiven per exam.

| # | Mode | Do this | It should |
|---|---|---|---|
| M1 | Each | Read “Before you start” | Say what this drive does when you leave |
| M2 | Strict | Reload in the exam | Lock, and wait for an admin |
| M3 | Grace | Reload, then select **Go back to fullscreen** within a few seconds | Go on to the camera check and back into the exam. No alert for the admin; “1 brief exit” in the sessions list |
| M4 | Grace | Then reload again | Lock, and wait for an admin |
| M5 | Grace | Switch to another app and wait 10 seconds before you come back | Lock, and wait for an admin |
| M6 | Grace | Open the side panel as your first exit | Lock, and wait for an admin |
| M7 | Grace | Reload, open the side panel, then go back to fullscreen with it open | Not let you in while it’s open, and wait for an admin after 8 seconds |
| M8 | Flag only | Reload, open the side panel, leave fullscreen | Never lock. Each shows on the session’s timeline as High |
| M9 | Any, with candidates in the exam | Change the mode on the drive’s page | Ask first. Only later locks follow the new mode |
| M10 | Grace or Strict | Take 5 or more exams offline together for over a minute (turn the Wi-Fi off) | Show “Possible network outage”. **Unlock all of these** needs a note, and each candidate still passes the check |

M3 is the one to time. The 8 seconds cover the reload and one click. If honest candidates on your network miss it, raise `grace_away_seconds` under `grace` in `intelliproctor/rules.json`.

On 23 December 2026, M1 to M5 and M8 to M10 passed in the built-in Chromium of the development tools, with a simulated camera and window. M5 was tried by leaving fullscreen, and M10 with six scripted candidates. M6 and M7 have only automated tests so far. None of these has been run in a real browser yet.

| Browser and version | M1 | M2 | M3 | M4 | M5 | M6 | M7 | M8 | M9 | M10 |
|---|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | | |

## Results

On 23 December 2026 the owner opened real side panels during an exam, and every one they tried locked it. The browsers and versions weren’t written down, and the other checks haven’t been run on real browsers yet. Fill in the table as you go; an empty cell means not tested.

| Browser and version | Side panel | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Chrome | Gemini, or any side panel | | | | | | | | | | | | | | | | |
| Edge | Copilot | | | | | | | | | | | | | | | | |
| Comet | Assistant | | | | | | | | | | | | | | | | |
| Brave | Leo | | | | | | | | | | | | | | | | |
| Firefox | AI chatbot sidebar | | | | | | | | | | | | | | | | |
| Safari (Mac) | None built in | – | – | | – | – | | | | | | | | | | | |

In the built-in Chromium of the development tools, with a simulated camera and window, checks 1 to 9 and 11 to 15 passed on 23 December 2026. That shows the code reacts; it doesn’t show how a real browser’s own panel behaves.

## What it can’t see

No browser is known to fail so far, but only the ones in the table with results have been tested. These get past it anywhere:

- **A browser panel that floats over the page** without resizing it or taking focus. The page can’t see the browser’s own windows. Check 5 finds these. Some browsers may show their assistant this way in fullscreen.
- **A panel that’s already open before the start**, where the browser hides the real screen size. Firefox’s `resistFingerprinting` does this, and Brave’s fingerprinting protection may.
- **An assistant that reads the page without opening anything**, or a desktop app that takes screenshots and never takes focus. Questions are pictures, so an assistant has to read them from a screenshot. Many can.
- **An extension’s layer that lets clicks through**, or one added deep inside the page as an ordinary element. The first is noted on the timeline without a lock; the second isn’t noticed.
- **An AI browser that says it’s Chrome.** Comet does this at the time of writing, so it usually isn’t recorded as an AI browser. Its side panel is caught like any other.
- **The text version of the questions**, which any assistant can read. Give it only to candidates who need it.
- **A phone or second computer** that the camera can’t see, or a phone seen only for a moment or in poor light. Repeated long looks at one spot are recorded, but don’t lock.
- **A brief exit that wasn’t innocent.** In Grace, one exit of a few seconds is forgiven, whatever it was for. After a reload the camera check follows, and nothing is watched until it’s done, though the questions stay hidden. The history shows both times.
- **A side panel called a reload.** The candidate’s page gives the reason, so a page someone has tampered with can say “reload”. The server forgives only when the page is back in fullscreen, at its size from the start, with nothing over it. A real page can’t pass that with the panel open. A tampered one can also lie about its size.
- **A page the candidate has changed** with developer tools or an extension. The server still refuses questions and answers while an exam is locked, but it only knows about a lock if the page reports it or goes quiet.
