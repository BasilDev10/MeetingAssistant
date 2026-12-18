# Meeting Assistant

A small window that sits next to Microsoft Teams, follows the meeting, and uses Claude to suggest:

- **a reply you could say** when someone asks you something,
- **questions you could ask** to move the meeting forward,
- **notes**: decisions, action items, numbers to double-check.

You can also **ask Claude about the meeting** ("what did they say about the budget?") and get a **summary** at the end. Arabic and English both work.

## Start here

Run **`setup.bat`** once, then **`start.bat`**. The first time, the app opens a short **setup guide**: your name, your Claude API key, and where the meeting text should come from. It checks each one for you, so you never have to edit a file by hand.

You can reopen that guide at any time: **Settings (sliders icon) > More > Setup guide**.

Press **F1** in the app for a one-page reminder of how to use it.

## Where the meeting text comes from

| Source | Cost | Works with | What you need |
|---|---|---|---|
| **Teams live captions or transcript** (default) | Free | The Teams app, or Teams in Edge/Chrome | Turn on captions (or the transcript) in the meeting |
| **Windows Live Captions** | Free | Any meeting app, any organizer | Windows 11 Live Captions (Win + Ctrl + L) with its speech pack installed |
| **Azure Speech** (optional) | Paid per hour of audio | Any meeting app | An Azure Speech key |

```
Teams captions / transcript ──► Meeting Assistant ──► Claude ──► suggestions in the window
   (Teams already turns speech into text; the assistant reads it from the meeting window,
    the same way screen readers do. Nothing is recorded.)
```

The assistant doesn't join the call. It reads the captions shown in your own Teams window, so lines come with the **speaker's name**.

It can't read Teams running inside **Citrix** or another remote desktop, because there Teams is only a picture of a remote screen. Use the Teams app on this PC, or Teams in the browser.

**Settings > Meeting text** shows what your chosen source can do, what it needs, and a **Check if it is ready now** button that looks at this PC and tells you the exact next step. The rest of that tab changes with your choice: Teams needs nothing else, Windows Live Captions asks only which speaker you listen through, and Azure Speech adds the devices and languages.

---

## 1. One-time setup

The Python environment is already installed in this folder. On another PC, run `setup.bat` first; it needs Python 3.10 or newer.

**Claude API key** (required):
1. Go to <https://console.anthropic.com>, sign in, and add billing (pay per use).
2. **Settings > API keys > Create key**. Copy it; it starts with `sk-ant-`.
3. In the app: **Settings > Keys**, paste it, and press **Save and test the Claude key**. (The setup guide asks for it too.) The key is written to `.env` in this folder; you can also paste it there by hand.

That's all for Teams captions. Azure is only needed for the Azure source (section 5).

Want to check everything at once from the console? **`start.bat --check`** prints the packages, the keys, and whether each meeting-text source is ready right now.

## 2. Using it in a Teams meeting

1. Double-click **Meeting Assistant** on the Desktop (or run **`start.bat`**; the shortcut does the same). A narrow window opens on the right side of the screen and stays on top. Keep the black console window open; closing it quits the app. To pin the shortcut, right-click it, choose **Show more options**, then **Pin to taskbar** or **Pin to Start**.
2. Open **Meeting setup** and fill in:
   - **Your name, as shown in Teams.** Your first name is enough. Your own lines then show as **Me**, and Claude knows which lines are yours.
   - **Your role**, and the **agenda, goals and facts you may need** (dates, numbers, status). Claude builds its suggested answers from these facts. It never invents facts; when one is missing it writes a placeholder like `[confirm the date]`.
   - Hold the same meeting often? Press **Save as...** next to **Saved setup** to keep the role, notes, reply language and knowledge files under a name, and pick it again next time.
3. In the Teams meeting, give the assistant text to read, in one of two ways:
   - **Transcription**: **More (...) > Record and transcribe > Start transcription**. Everyone in the meeting sees that transcription has started, and Teams keeps the transcript.
   - **Live captions**: **More (...) > Language and speech > Show live captions**. Only you see them. If that menu offers only "Turn on RTT", your organization has turned live captions off. Then use transcription, Windows Live Captions (section 4), or ask IT to enable live captions.

   If both are on, the assistant reads the transcript. If people speak Arabic, set the spoken language under **Language settings** in the transcript or captions panel.
4. Press **Start listening** in the assistant. The first time, the Teams meeting window must be **visible on screen for a moment** so the assistant can connect. After that it keeps reading even when other windows cover it.
   - If Teams is in a browser, keep the meeting **tab selected**.
   - The second screen is a good place for the meeting.
   - Not sure it will work? **Settings > Meeting text > Check if it is ready now** says what is still missing.
5. Read the suggestions as they come:
   - **They asked you**: shows up when someone asks you a question. Click the reply to copy it.
   - **You could ask**: click a question to copy it.
   - Hover over the card to stop it changing while you read. Use **‹ ›** to see earlier suggestions.
6. **Suggest now** asks Claude right away. **Auto** turns automatic suggestions on or off.
7. Ask about the meeting in the box at the bottom, or press one of the chips above it: **Catch me up**, **Action items**, **Decisions**, **My turn**.
8. Press **Stop** when the meeting ends, then **Summary**.

Transcripts are saved as Markdown files in the `sessions` folder (Settings > More > **Saved meetings**). Use Settings > More > **New meeting** to start a fresh transcript.

Want to see it first? `start.bat --demo` plays a scripted meeting and uses Claude. `start.bat --demo --offline` shows the window only, with no Claude calls.

### Keyboard

| Key | Does |
|---|---|
| **Ctrl + Enter** | Suggest now |
| **Ctrl + K** | Jump to the Ask box |
| **Ctrl + F** | Find in the transcript |
| **Ctrl + S** | Write the summary |
| **Ctrl + L** | Start or stop listening |
| **Ctrl + ,** | Settings |
| **F1** | How to use this |
| **Esc** | Close a dialog |

### Knowledge files

Under **Meeting setup > Knowledge** press **Add files...** or **Add a folder...** to pick `.md` or `.txt` files (or type a path under *or type a path*). A folder means only the files directly inside it. Claude gets them as reference with every suggestion, Ask and Summary, so it can answer detailed questions about your project. Facts in the **meeting notes** win over the knowledge files, because they're newer. When something is in neither, Claude says so instead of guessing.

- Each file shows its size and estimated tokens. Above about 50,000 tokens you get a warning; above 150,000 the knowledge is not sent at all.
- `.env`, `appsettings*.json`, `*.config` and `*.pfx` files are never read, even inside a listed folder.
- Lines that look like secrets (`password=`, `pwd=`, "secret", "token", "apikey", `Server=...;`) are left out, and the window shows how many.
- Files are read again only when they change. **Reload** forces a fresh read.
- The knowledge is cached by the Claude API. The first request (and the first after 5 minutes without requests, or after a file changes) writes the cache; the requests after that read it at about 5% of the normal input price. For a fact sheet of ~11,000 tokens that is roughly $0.06 to write and $0.002 per request to read.

### Shared screen

Press **Screen: off** to turn it **on**. While someone shares their screen or a presentation in the Teams meeting, the assistant checks the shared area of the Teams meeting window every 3 seconds, on your PC. Each time a new slide or page appears and stays for a moment, Claude describes it once: title, main points, exact numbers and dates. That description is added to the transcript as a **Shared screen** line, so suggestions, Ask and Summary know what was shown.

- Nothing is captured or sent while nobody is sharing. A moving mouse pointer doesn't count as a new screen; a new slide, an edited line or one more bullet does.
- At most one description every 15 seconds; each costs about 1 cent.
- The pictures go to the Claude API, like the transcript. Turn it on only where that's acceptable.
- Works with the Teams app and Teams in Edge/Chrome, with any meeting text source. The Teams meeting window may be covered by other windows, but not minimized.

## 3. Costs

- **Teams captions/transcript**: free, included in Teams.
- **Claude**: you pay per use. With the default model (Claude Opus 5.5, fast setting), a busy one-hour meeting costs **roughly $1-3**. Claude Sonnet 5.5 costs about half that, and Claude Haiku 5.5 a few cents. Change the model under Settings > Claude. The bottom of the window shows a running estimate. Fewer calls cost less: raise **Suggest at most every**.
- **Azure Speech** (only if you choose it): billed per hour of audio.

## 4. Windows Live Captions (any meeting, even when you're not the organizer)

Use this when you can't start the Teams transcript, for example in a vendor's meeting, and live captions are off in your Teams.

1. Press **Win + Ctrl + L** to open Live Captions, the caption bar built into Windows 11. The first time, click **Yes, continue**. It then downloads its speech pack once; after that it runs fully offline, on your PC.
2. In the assistant: Settings > **Meeting text** > **Windows Live Captions**.
3. Press **Start listening**. If Live Captions isn't open, the assistant opens it.

Good to know:
- It captions everything your PC plays, so the other people all show as **Others** (no names), and notification sounds or videos get captioned too.
- Your own voice is included only if you turn on **Include microphone audio** (gear > Preferences). **After changing that option, close Live Captions with its X and reopen it (Win + Ctrl + L)**; until then it keeps ignoring the microphone. It uses the Windows default microphone (Settings > System > Sound > Input).
- The assistant labels your own lines **Me**. It watches how loud your PC's sound output is (only the volume, kept for a minute, nothing recorded): a line spoken while the PC was quiet must come from your microphone. Pick which output it watches under Settings > Meeting text > **Who is speaking**. Two cases still show as Others: lines that were already in the Live Captions bar when you pressed Start, and anything you say while someone else is talking.
- Set the language under the Live Captions settings (gear icon). English works best; other languages depend on what Windows offers on your PC.
- **If "Setting up live captions" never finishes**, the speech pack download is blocked. On some company networks the Microsoft Store fails with error 0x80072EE2. Connect once to another network, for example a phone hotspot, open the Store page "Speech Pack - English (United States) - MTL", and click **Retry**. Or ask IT to install it.

## 5. Optional: Azure Speech (any meeting app)

Use this when the meeting isn't in Teams. It listens to your speakers ("Others") and microphone ("Me").

1. In the Azure portal, click **Create a resource** and search "Speech service". Pick the tile named **Speech** by **Microsoft** (type: *Azure Service*). The other tiles are third-party products and won't work with this app.
2. Fill in your subscription, a resource group, a region close to you, and a unique name.
3. **Pricing tier: Standard S0** (pay per use). The free **F0** tier also works, but it allows only one channel at a time. With F0, turn off **Transcribe my microphone too** in Settings.
4. After it's created, open **Keys and Endpoint**. Copy **KEY 1** and the **Location/Region** short code (for example `westeurope`).
5. In the assistant: **Settings > Keys**, paste the key and the region, and press Save. Then **Settings > Meeting text > Azure Speech**.
6. Check it: `start.bat --test-azure` (say something), and `start.bat --test-audio` (play a video and talk; both bars should move).

With Azure, use a headset, or keep the **echo gate** on. If the "Others" bar doesn't move, pick the speaker Teams uses (Teams: Settings > Devices) under Settings > Meeting text > Who is speaking.

## 6. Privacy and consent

- With Teams captions, the assistant reads only what your own Teams window shows you. When you use Teams transcription, Teams itself tells everyone it has started.
- The meeting text goes to **Anthropic's Claude API** to make suggestions. With Azure, the audio also goes to **Azure Speech**. Tell the other participants you're using an AI assistant, follow your company's policy, and check with IT before using it in confidential meetings.
- Keys stay in `.env` on your PC. Transcripts stay in `sessions\`. Your saved setups stay in `profiles.json`. The window is served only on `127.0.0.1` (your own PC) and needs a secret token, so other websites can't read or control it.
- If one of Claude's safety checks declines a request, the API retries it on another Claude model automatically (server-side fallback). This is rare in business meetings.

## 7. Giving this app to someone else

**Settings > More > Give it to someone** writes a zip to your Desktop with the program in it and **nothing personal**: not your keys, not your name, role or meeting notes, not your saved setups, not your saved meetings, and not your reference files in `knowledge\` (there is a tick box if you do want to include those).

The same from the console: `start.bat --share`.

What they do:
1. Unzip it anywhere on a Windows PC.
2. Run `setup.bat` once (Python 3.10 or newer).
3. Run `start.bat`. The setup guide asks for their name and their own Claude API key.

They need their own Claude API key; keys are billed per use, so don't share yours.

## 8. Troubleshooting

| Message or problem | Fix |
|---|---|
| Not sure whether it will work | Settings > Meeting text > **Check if it is ready now**, or `start.bat --check` |
| "In the Teams meeting, start the transcript..." | Transcript and captions are both off. Start the transcript, or turn on live captions if your Teams offers them. |
| Only typed RTT text appears, not spoken words | Live captions are turned off in your Teams. Start the transcript instead, use Windows Live Captions, or ask IT to enable live captions. |
| "Windows Live Captions is still setting up..." | Its speech pack hasn't downloaded. See section 4: download it once on another network (e.g. phone hotspot), or ask IT. |
| "Bring the Teams meeting window to the front once..." | The meeting window is hidden or minimized. Show it once; after that it can be covered. |
| "Waiting for your Teams meeting..." | No Teams meeting window was found. In a browser, select the Teams tab. |
| Nothing appears although Teams shows captions | Press **Stop**, then **Start**, with the meeting window visible. |
| Your own lines appear under your name instead of **Me** | Put your name as shown in Teams in **Meeting setup** and press **Save**. |
| "No Claude API key" | Settings > Keys, paste the key, press **Save and test the Claude key**. |
| "Can't reach the Claude API" | Your network may block it. Ask IT to allow `api.anthropic.com`. |
| The file picker doesn't open | Type the path under **or type a path** in the Knowledge section. |
| Azure: "too many at once" | You're on the free F0 tier. Turn off **Transcribe my microphone too**, or use Standard S0. |
| The window is too small or too large to read | Settings > Window > **Text and button size**. |

## 9. Settings reference

Settings (the sliders icon) has five tabs. **Meeting text** changes with the source you pick, so it only ever shows what that source actually uses. Tick **Show advanced settings** for the last few.

Everything is stored in `settings.json`, which is created on first run. Delete that file to go back to the defaults.

| Setting | Tab | Default | Meaning |
|---|---|---|---|
| `transcription` | Meeting text | `teams` | `teams` = Teams captions or transcript, `windows` = Windows Live Captions, `azure` = Azure Speech from the audio |
| `speaker_device` | Meeting text | Windows default | With `windows`: the output watched to tell your voice from theirs. With `azure`: the output that is transcribed as "Others". |
| `mic_device`, `capture_mic`, `echo_gate` | Meeting text | | Azure Speech only |
| `languages`, `custom_words` | Meeting text | `en-US, ar-SA` | Azure Speech only |
| `model` | Claude | `claude-opus-5-5` | `claude-opus-5-5`, `claude-sonnet-5-5` or `claude-haiku-5-5` |
| `effort` | Claude | `low` | How much Claude thinks: `low` is fastest |
| `suggest_every_seconds` | Claude | `20` | Minimum time between automatic suggestions. A question to you triggers one sooner. |
| `max_transcript_chars` | Claude (advanced) | `120000` | In long meetings, older parts are compressed into notes after this |
| `window_on_top` | Window | on | Keep the window above Teams |
| `auto_suggest` | Window | on | Suggest automatically while people talk (the **Auto** button changes this too) |
| `auto_listen` | Window | off | Start listening as soon as the app opens |
| `theme` | Window | `system` | `system`, `light` or `dark` |
| `text_size` | Window | `100` | Size of the whole window, 85 to 140 percent |
| `port` | Window (advanced) | `8765` | Local port for the window; takes effect at the next start |
| `my_name`, `my_role`, `meeting_notes`, `reply_language`, `knowledge_files` | Meeting setup | | About you and this meeting; a **saved setup** stores all but `my_name` |

## 10. Console commands

```
start.bat                     normal use
start.bat --check             keys, packages and whether each meeting-text source is ready
start.bat --share             make a zip of the app to pass on, with nothing personal in it
start.bat --demo              a scripted meeting (still uses Claude)
start.bat --demo --offline    preview the window only, no Claude calls
start.bat --test-claude       check your Claude API key
start.bat --test-azure        check Azure speech-to-text with your mic
start.bat --test-audio        show live volume levels for speaker and mic
start.bat --list-devices      list speakers and microphones
```

## Files

```
start.bat / setup.bat     run / install
.env                      your keys (private; written by Settings > Keys)
settings.json             your settings
profiles.json             your saved meeting setups
sessions\                 saved meetings
knowledge\                reference files for Claude
assistant\                Python code
  config.py                 settings, keys, and the settings screen's layout
  sources.py                the three meeting-text sources and whether each is ready
  teams_captions.py         reads the Teams transcript / captions panel
  windows_captions.py       reads the Windows 11 Live Captions bar
  audio.py / stt.py         Azure Speech: capture and recognition
  copilot.py                talks to Claude
  knowledge.py              reference files
  profiles.py               saved meeting setups
  share.py                  the zip you pass on
  picker.py                 the Windows file and folder pickers
  screen.py                 describes a shared screen
  server.py / hub.py        the local web server and its live events
  app.py                    wires it all together
ui\                       the window (HTML/CSS/JS) and the app icon (icon.ico)
tools\make_icon.py        draws icon.ico; run it again after changing the drawing
```
