# Laneview

Matchups, live draft and per-game review for League of Legends.

| In a browser | On Windows |
|---|---|
| **[Open the website](https://juntinghu11-jpg.github.io/lol-matchup/)**<br>Nothing to install. | **[Download the app](https://github.com/juntinghu11-jpg/lol-matchup/releases/latest)**<br>Run `Laneview_…_x64-setup.exe`. It follows your champ select and reviews your games. |

中文：[打开在线网页](https://juntinghu11-jpg.github.io/lol-matchup/) · [下载 Windows 程序](https://github.com/juntinghu11-jpg/lol-matchup/releases/latest)（下载 `-setup.exe` 安装。程序没有签名，Windows 弹出提示时点"更多信息"，再点"仍要运行"。）

The app is not code-signed, so SmartScreen will warn: click "More info", then "Run anyway". Without installing: `Laneview.exe` on the same release page. From source: see [Live draft](#live-draft-optional-local) and [Desktop app](#desktop-app).

A static page for League of Legends matchups in all five roles: head-to-head win rate with a 95% confidence interval, gold, XP and CS difference at 15:00, lane and solo-kill advantage tags, win rate by game length, jungle full-clear times and ability cooldowns.

Data refreshes about every 12 hours through GitHub Actions (GitHub often starts a scheduled run several hours late) and is served by GitHub Pages.

## Sources

| Data | Source | Refresh |
|---|---|---|
| Matchup win rates and games, win rate by game length | [lolalytics](https://lolalytics.com) champion pages, Gold+ all regions | 12 h |
| Builds: starting items, 3-item core, boots, item slots 1-5 | same lolalytics pages (no extra requests) | 12 h |
| Win rates of two champions on the same team, every role pair | the "Synergy" data of the same lolalytics pages, one request per champion and role | 12 h |
| Lane advantage, solo-kill advantage, play style, tip | [OP.GG MCP](https://github.com/opgginc/opgg-mcp), each champion's most common opponents | 24 h |
| Gold, XP and CS difference at 15:00, wins/loses-lane verdict | [MetaBot.GG](https://metabot.gg/en/league/methodology) counters pages: each champion's main role only, Emerald+, NA/EUW/KR ranked, current patch | 12 h |
| Full-clear times | [JungleClear](https://jungleclear.lol) | 7 days |
| Champions, spells, items, icons | Riot Data Dragon | on new game version |
| Ability targeting (unit-targeted or skillshot, dash or teleport), for the ability tags | [CommunityDragon](https://www.communitydragon.org/) game files, current patch | on new game version |

Ability tags (crowd control, damage types, shield, heal, stealth, move speed) come from the tooltip text in Riot Data Dragon. Whether an ability is aimed at a unit or is a skillshot, and whether it is a dash or teleport, comes from CommunityDragon. A few abilities whose crowd control Riot's tooltip does not mark, or marks although it only affects minions, are corrected by the short `CC_FIX` table in `fetch/fetch.py`, checked against the League wiki.

Requests are low frequency with an honest User-Agent. A source that answers 403, 429 or a challenge page is stopped for that run and the last good data is kept; the "updated" time on the page is the age of the matchup data, not of the last run.

MetaBot.GG allows reuse of its data on the condition that it carries a link, without `nofollow`, to the MetaBot page it came from. In the opponents table each lane number is itself that link; in the matchup panel the link sits under the numbers. MetaBot prints each counters row from the opponent's side; when the opponent's own page has the pair, its numbers are shown as they stand, otherwise the sign is flipped and the page says so.

lolalytics filters games by each player's own rank, so champion A's page and champion B's page do not cover the same games. The page averages both perspectives (as DraftGap does), for lane opponents and across lanes, and lists both raw numbers for lane opponents. Players inside the rank filter win about 50.9% of their games, so a figure from one page runs high: when only one page has a pair, that lift is taken out, a duo is compared with what its two champions predict with the lift counted once, and a champion's game-length chart is compared with its role's average rather than 50%.

The draft page adds up a whole-team win rate with DraftGap's method: each champion's own win rate, plus how far each of the 25 matchups and each side's 10 ally pairs is from what the champions' own win rates predict. A pair with few games is pulled toward the prediction. DraftGap pulls every pair equally hard (1,000 games); here the amount is estimated from the data at every refresh for each kind of pair, from about 500 games for top against top to about 5,000 for top against support, because 45 small errors add up. The pick table ranks champions by that same total with the champion in the slot. It is an estimate from the draft alone: it knows nothing about the players, it assumes the parts simply add up, and it has not been checked against real game results yet. The page says a side is favoured only when the 95% range is past 50%, and "leaning" from 80%.

## Layout

- `fetch/fetch.py` writes `site/data/*.json` and `site/img/`. Python standard library only. `index.json` also carries `laneShare`: each champion's share of games in each of the five lanes, taken from lolalytics pages the fetch already loads. It appears after the next refresh.
- `site/index.html` reads the JSON. No build step.
- `.github/workflows/refresh.yml` runs the fetch on a schedule, keeps caches in the Actions cache and deploys `site/` to Pages.

Run locally:

    python -I fetch/fetch.py            # full run, about an hour
    python -I fetch/fetch.py --limit 5  # first 5 champions
    python -m http.server 8765 --bind 127.0.0.1 --directory site

## Live draft (optional, local)

`live/live.py` lets the page follow champ select the way a desktop draft app does: when you hover or lock a champion, or an enemy pick is revealed, the page jumps to your matchup. A web page cannot talk to the League client, so this small local program reads the client and serves the page and a tiny `/draft` endpoint from the same address.

Requirements: Windows or macOS, Python 3.9+, the League client running. No packages to install.

Run it:

    python live/live.py            # or double-click live/start.bat on Windows
    python live/live.py --demo     # scripted draft, no client needed

It opens `http://127.0.0.1:8766/`. Other options: `--port`, `--no-open`, `--lockfile PATH` (if the client is installed somewhere unusual), `--site URL`, `--local-data` (use `site/data` and `site/img` from this checkout instead of the published ones).

What it reads, and when. Everything comes from the League client on this PC (`127.0.0.1`), with GET requests only. To find the client it reads the client's lockfile; the password in it stays in memory and is never printed, logged, written or sent. While you are in champ select it reads the champ-select session (phase, picks, hovers, bans, assigned positions). While the page is open it asks the client who is logged in about every 10 seconds, so that it can tell your team in a live game and notice an account switch; the account id is kept in memory only. When you open the Games view, and afterwards in the background until your recent games are all read, it reads your match history and each listed game's details and timeline. It also reads the client's champion list, to turn champion ids into names. The draft state it serves contains champion ids, positions, phase and a timestamp, and no summoner names, Riot IDs or account ids.

What it stores on disk. In your user data folder (`%LOCALAPPDATA%\lol-matchup-review` on Windows, `~/.local/share/lol-matchup-review` elsewhere):

- `reference.json`: per-player statistics derived from your games (role, queue, patch, rounded metric values), used to compare your games with each other. It has no names, Riot IDs, account ids or game ids. Rows are grouped under an account tag that cannot be turned back into your account id.
- `review-secret.bin`: a random key created on first use, from which that account tag is computed.

The desktop app also keeps a log under `%LOCALAPPDATA%\lol-matchup`.

What it never does. It never writes to the client, never sends anything from the client anywhere, never starts or stops League or Riot processes and sends no keyboard or mouse input.

Removing the data. `python live/live.py --clear-store` deletes `reference.json`, or delete the folder above. `review-secret.bin` is kept on purpose; delete it by hand if you want everything gone.

What goes over the network: the server listens on `127.0.0.1` only and rejects other `Host` headers. Nothing from the client is sent anywhere. But the helper does make ordinary web requests on your behalf: it fetches the site's data files and champion icons (from the `--site` host, GitHub Pages by default) and the champion list from Riot Data Dragon. Those servers can see your IP address and which data files and champion icons are requested, and since the page asks for icons of the champions in your draft, that tells them roughly which champions you are looking at. Your browser also loads item icons straight from Data Dragon. No summoner name, Riot ID or account id is in any request.

Enemy roles, and the roles of allies the client sends without a position, are predicted with DraftGap's method: every assignment of the unplaced champions to the free roles is weighted by the product of each champion's share of games in that role (lolalytics lane shares when present, otherwise the role tables, with 0.5% for a role with no data), and the most likely assignment is used for the matchups. Click a role icon on a tile to lock it. The prediction is wrong sometimes. Your lane opponent is the enemy predicted in your position.

中文快速开始：
1. 装好 Python 3.9 或更新版本，打开英雄联盟客户端。
2. 双击 `live/start.bat`（Mac 用 `python3 live/live.py`），浏览器会打开本机页面。
3. 进入选人后页面自动跟着切换；不想跟就取消"跟随选人"。想先试试效果，加 `--demo`。

## Game review (local)

The Games view reviews one game you played. It only appears when the page is served by the local helper or the desktop app, because the data comes from your League client.

What you get: six sub-scores (farming, fighting, map, survival, vision, utility) and a total, each on 0 to 100 where 50 is the reference, each with a range such as "68 (60 to 75)". Only your own score is shown: the other nine players appear as champion and role, because Riot's policies do not allow a channel for evaluating other players.

What it is compared with:

- Your lane opponent in that game.
- For the lane figures (gold, XP and CS difference at 10 and 15 minutes), what that matchup normally gives: MetaBot's Emerald+ matchup expectation, used when the pairing has at least 300 games. Each shown figure links to its MetaBot page.
- Your own earlier games on this PC, once there are 10 for the role. Before that the score is labelled as a trial and leans on the lane opponent.

What it is not: not a skill rating. There is no number that carries over between games, no leaderboard, no rank estimate and no MVP.

Limits, stated plainly:

- It cannot see shot-calling, pings, intent or anything else outside the client's match data.
- Results from few games are marked as trial.
- It has not been validated against human judgement yet. A blind-review mode for that is planned and is not in this version.
- The matchup expectation is Emerald+ data, and your games may be at a lower rank.

What may be claimed: the formula and weights are in `live/score.py`. Winning is not an input. Lane results are adjusted for the matchup. No single metric can move the total by more than 12 points. Games under 15 minutes and remakes are not scored. This page makes no claim that the review is fairer or more accurate than other sites.

## Desktop app

Laneview is also a normal Windows app: its own window, no console, no browser tabs. It shows the same page as the site, served by the local helper, so the live draft and the Games view work.

Install: download the installer from the [latest release](https://github.com/juntinghu11-jpg/lol-matchup/releases/latest): `Laneview_*_x64-setup.exe`, or the `.msi`. Run it and start "Laneview" from the Start menu. For a desktop shortcut, copy the Start menu entry to the desktop. The installers are built by the release workflow and are not code-signed, so Windows SmartScreen will warn. Click "More info", then "Run anyway". SHA-256 hashes are in `SHA256SUMS.txt` on the release page.

No install: `Laneview.exe` from the same page opens the page in an Edge or Chrome app window instead. From source (needs Python 3), double-click `live/start-app.bat`.

What it does is described under "Live draft" above: it reads the League client's local files and API (read-only) and downloads the matchup data and icons from the public site. Nothing from your PC is uploaded. The helper only listens on `127.0.0.1`, never starts or stops League or Riot processes, and the app window can only show that local page. Links to other sites open in your normal browser.

Where things are:

- Logs: `%LOCALAPPDATA%\lol-matchup\helper.log` (installed app), `%LOCALAPPDATA%\lol-matchup\app.log` (the no-install exe).
- Window data of the installed app: `%LOCALAPPDATA%\app.laneview.desktop`.
- No-install exe window profile: `%LOCALAPPDATA%\lol-matchup\app-profile`. The default port keeps its settings; a copy started with `--port N` has its own profile and does not share them.
- Game-review reference file and key: `%LOCALAPPDATA%\lol-matchup-review`.
- The folder names `lol-matchup` and `lol-matchup-review`, and the `app` field of the helper's `/draft`, keep the project's earlier name on purpose, so existing data and the page's handshake keep working.

Closing the window stops the helper too. A second launch brings the existing window to the front.

To remove it: uninstall "Laneview" in Windows Settings (or delete `Laneview.exe`), then delete the folders above.

## Disclaimer

This project isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.

CommunityDragon was created under Riot Games' "Legal Jibber Jabber" policy using assets owned by Riot Games. Riot Games does not endorse or sponsor this project.

## Licence

The code is under the [MIT licence](LICENSE). Third-party code and assets are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The licence does not cover the match data or Riot's names and images, which belong to their sources.
