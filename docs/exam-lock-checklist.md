# Exam lock: checks by hand

A web page can’t ask a browser whether its side panel is open. The lock works from what the page can see: its own size, whether it has focus, whether it’s visible, and whether it’s in fullscreen. That catches many side panels, not all of them, so test the real browsers and write down what happened.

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

Use Cmd in place of Ctrl on a Mac.

## Results

| Browser | Side panel | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Chrome | Gemini, or any side panel | | | | | | | | | | | | |
| Edge | Copilot | | | | | | | | | | | | |
| Comet | Assistant | | | | | | | | | | | | |
| Brave | Leo | | | | | | | | | | | | |
| Firefox | AI chatbot sidebar | | | | | | | | | | | | |
| Safari (Mac) | None built in; check 3 and 6 to 12 | – | – | | – | – | | | | | | | |

## What it can’t see

- **A panel that floats over the page** without resizing it or taking focus. Check 5 finds these. Some browsers may show their assistant this way in fullscreen.
- **A panel that’s already open before the start**, where the browser hides the real screen size. Firefox’s `resistFingerprinting` does this, and Brave’s fingerprinting protection may.
- **An assistant that reads the page without opening anything**, or a desktop app that takes screenshots and never takes focus.
- **A phone or second computer** that the camera can’t see.
- **A page the candidate has changed** with developer tools or an extension. The server still refuses questions and answers while an exam is locked, but it only knows about a lock if the page reports it or goes quiet.
