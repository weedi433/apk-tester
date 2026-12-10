# APK tester

Upload an APK in your browser. It is tested on several Android emulators (one
"person" per emulator: small phone, big text, other language, dark mode...) on
GitHub's free runners, with free AI models. You get a report: every issue with
the screenshot it was seen on.

Built on the ideas and parts of [mobile-agent-testers](https://github.com/pierridotite/mobile-agent-testers)
by Pierre Raffalli (MIT; see LICENSE and NOTICE): personas, the screen reader script.
The agent loop, the free-model router and the web page are new.

## How a phone is tested
On each emulator a robot opens the app and presses **every control it finds**, screen after screen (it scrolls to find
more and goes Back), until nothing new is left or the step limit is reached. It never presses controls named like
delete, pay or sign out (several languages; you can add words on the page). The AI looks at each **new screen once** and
reports what is wrong for that person (small phone, big text, other language...). Because the AI is asked once per
screen and not once per tap, the free limits last much longer. If the AI is out of quota the robot goes on and the
report says which screens the AI could not review.

The report has, for every phone: screens seen, controls pressed, every issue with its screenshot, a picture of every
screen, and the list of what the robot pressed.

## One-time setup
1. Install the GitHub CLI and log in: `brew install gh && gh auth login` (allow the `workflow` permission).
2. `python3 tool.py setup yourname/apk-tester` makes the public repo, uploads this project and sets an encryption secret.
3. Make a free AI key and store it (paste when asked). One is enough, more is better:
   ```
   gh secret set GEMINI_API_KEY     --repo yourname/apk-tester   # aistudio.google.com
   gh secret set OPENROUTER_API_KEY --repo yourname/apk-tester   # openrouter.ai
   gh secret set GROQ_API_KEY       --repo yourname/apk-tester   # console.groq.com
   ```

## Every time
`python3 tool.py` opens the page. Choose the APK and the phones, press the button.
Write what the app is in the Instructions box (optional). A run takes about 10 to 30 minutes. You can close the page: earlier runs are listed when you come back.

## How the free models take turns
`tester/router.py` tries the providers in `tester/providers.json` in order. When one answers
"limit reached" (HTTP 429) it rests for the time it asks for, the next one is used, and the first
returns when its rest is over. Model names of free tiers change: edit `providers.json` if one stops working.

## Before the emulators start
A first job asks every AI provider one tiny question with a tiny picture. If a key is wrong, a model name is
retired, a model cannot see images or a free limit is used up, the report says so at the top with the provider's own reason.

## Honest limits
- Apps that need hardware (Bluetooth, a USB dongle, a car) cannot connect inside an emulator. Only the screens
  that open without the connection are tested, unless the app has a demo mode that fakes the connection.
- Free vision models read screens less well than paid ones: they miss things and sometimes see
  things that are not there. Check each issue on its screenshot.
- Free tiers have daily limits. If all keys are used up, a phone stops early and the report says so.
- The repo must be public for free runners. Your APK is encrypted before it leaves your computer, kept only
  during the run, and removed after it. The AI sees screenshots of your app, so do not test an app with secret data.
- Android only.

## Tests
`python3 -m unittest discover tests`
