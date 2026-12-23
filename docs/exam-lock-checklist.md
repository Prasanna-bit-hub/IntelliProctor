# Exam lock: checks by hand

A web page can’t ask a browser whether its side panel is open. The lock works from what the page can see: its own size, whether it has focus, whether it’s visible, and whether it’s in fullscreen. It also looks for anything an extension adds on top of the page, and for a phone in the camera. That catches many assistants, not all of them, so test the real browsers and write down what happened.

## Before you begin

1. Run the app and open it in the browser you’re testing. Use a webcam.
2. Check in with a new candidate ID for each browser.
3. Sign in to `/admin/sessions` on a second device, or in another window. Once the exam is locked, you can switch windows freely.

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
- **A page the candidate has changed** with developer tools or an extension. The server still refuses questions and answers while an exam is locked, but it only knows about a lock if the page reports it or goes quiet.
