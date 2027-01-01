# Teleprompter script for Stagehand

One script is one JSON file. The person reads it from the teleprompter, and the app changes the OBS scene, which moves the camera to the
shot saved for that scene. A new file turns up in the app's list by itself.

## 1. Which scenes

    curl -s -m 5 http://127.0.0.1:8797/state                    # app.scenes: "name", and "shot" (null: no saved shot)
    curl -s -m 5 http://127.0.0.1:8797/teleprompter/scripts     # "folder": where to save; "scripts": the ones there are
    curl -s -m 5 http://127.0.0.1:8797/teleprompter/state       # "speed": the person's reading speed, words a minute

**They want their own scenes used** ("the scenes I have in OBS"), or don't say and Stagehand runs with OBS:
- Take the names from `app.scenes`. Look at the pictures of their shots ([SKILL.md](SKILL.md), "See what a scene shows") to know which one shows what. No pictures: go by the names.
- Prefer scenes whose `shot` is not null. At the others the scene changes too, but the camera does not move: use them if the script
  needs them, and tell the person which ones need a saved shot.
- The script needs one they don't have: plan it, as below.

**They want their own scenes used, but Stagehand isn't running, or isn't connected to OBS:** stop, and offer to start it ([SKILL.md](SKILL.md), "No answer"), so that you can see the scenes. Write without it only if they say so.
Then take the names they give you (or `app.shots` in `stagehand.json`: `name` and `still`, a picture in `stagehand-stills/`; open nothing else in that file, it holds a password), and
end with: "Scene names not checked. Check this script with Stagehand running before you record."

**There are no scenes yet, or they only want a script:** don't stop. Plan the scenes: as few as it needs, usually two or three, with short plain names ("Wide", "Coffee close-up").
Give them the list with the script: each name, and what its picture should show. If Stagehand runs with a camera chosen, offer to make the missing ones in OBS ([SKILL.md](SKILL.md), "Making scenes"),
and do it only after a yes. Then they aim and save a shot for each, and you check the script again.

Ask at most one short question, and only if you can't write without the answer. Never make up facts, prices or claims about a product: keep to
what the person said, or leave them out and say so. No length given: about a minute.

## 2. Write it

`<folder>/<short-name>.json`, UTF-8. Don't overwrite a script unless asked to change it, and never `example.json`.

    {
      "title": "Coffee in one minute",
      "parts": [
        { "camera": "Wide" },
        { "say": "Good morning! This is the fastest coffee I know." },
        { "do": "Press the coffee button", "seconds": 4 },
        { "say": "Now it grinds the beans, and that takes about ten seconds. Come and have a closer look." },
        { "camera": "Close-up", "say": "Look at that. The whole kitchen smells of it." },
        { "do": "Hold up the cup", "say": "And it takes less than a minute, from the first press to the first sip." },
        { "seconds": 2 },
        { "camera": "Wide", "say": "See you tomorrow!" }
      ]
    }

Only `title` and `parts`. Each part has one or more of these, and nothing else:

| Key | What it is |
| --- | --- |
| `camera` | The scene to change to, by its exact name in OBS. It changes as this part begins. |
| `say` | The words to read out, exactly as spoken. No stage directions, no emoji. |
| `do` | What to do. Shown in blue, not read out. |
| `seconds` | How long the whole part takes, words included: it replaces the reading time. Leave it out where there is something to say: then it goes by the number of words. |

What makes it work on camera:
- **Begin with a `camera`.**
- **At least 8 seconds between two camera changes.** The head needs 5 to 7 seconds to get there. Count it for every change, the first one too: the
  words from one `camera` to the next, times 60, divided by their speed, plus the `seconds`. At 140 words a minute, 8 seconds are 20 words. Too
  short: say more, give something to do, or leave that change out. The same from the last change to the end.
- **A scene added to a finished script** takes the place of one that shows the same, or comes in where that leaves 8 seconds on both sides.
- **Change the camera just before the thing to look at**, so that the shot is ready when it happens. For something quick (a button, a pour), change
  one part earlier.
- `camera` and `do` come with the first line of their part. For a later sentence, start a new part.
- **Short, spoken sentences, 12 words at most.** Longer ones are cut in two on the screen. Write numbers and abbreviations as they are said.
- One thing to do at a time, short, and with enough `seconds` to do it.
- Their speed is the number of words in a minute: 140 if you don't know it.

## 3. Check it, always

    ./stagehand check <file>

`OK`, or what is wrong. Fix it and check again. A `Note` after `OK` is a scene without a saved shot: leave it and tell the person. `WRONG` with "There is no scene" is right for
a scene that is still to be made: leave it too, say so, and check again once it is there. Until then that camera change is skipped.
Tell them the length from `"total"` in the list from step 1: it is in seconds, at their speed. The time `check` prints is at 140 words a minute:
without Stagehand running, say that the length is a guess, and look again once it runs.

## 4. Tell the person

In a few plain sentences: the title to look for, about how long it takes, which scenes it uses, and what they have to do before they start (a missing
shot, something to have ready). To change it, they just ask. If a script is open while you change it, they have to open it again.

**Don't start the script by yourself, and never record.** They ask you to start it: [SKILL.md](SKILL.md), "Start a script".
