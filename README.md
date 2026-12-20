# LoL matchup lookup

A static page for League of Legends matchups in all five roles: head-to-head win rate with a 95% confidence interval, gold, XP and CS difference at 15:00, lane and solo-kill advantage tags, win rate by game length, jungle full-clear times and ability cooldowns.

Data refreshes every 12 hours through GitHub Actions and is served by GitHub Pages.

## Sources

| Data | Source | Refresh |
|---|---|---|
| Matchup win rates and games, win rate by game length | [lolalytics](https://lolalytics.com) champion pages, Gold+ all regions | 12 h |
| Builds: starting items, 3-item core, boots, item slots 1-5 | same lolalytics pages (no extra requests) | 12 h |
| Lane advantage, solo-kill advantage, play style, tip | [OP.GG MCP](https://github.com/opgginc/opgg-mcp), each champion's most common opponents | 24 h |
| Gold, XP and CS difference at 15:00, wins/loses-lane verdict | [MetaBot.GG](https://metabot.gg/en/league/methodology) counters pages: each champion's main role only, Emerald+, NA/EUW/KR ranked, current patch | 12 h |
| Full-clear times | [JungleClear](https://jungleclear.lol) | 7 days |
| Champions, spells, items, icons | Riot Data Dragon | on new game version |

Requests are low frequency with an honest User-Agent. A source that answers 403, 429 or a challenge page is stopped for that run and the last good data is kept.

MetaBot.GG allows reuse of its data on the condition that it carries a link, without `nofollow`, to the MetaBot page it came from. In the opponents table each lane number is itself that link; in the matchup panel the link sits under the numbers. MetaBot prints each counters row from the opponent's side; when the opponent's own page has the pair, its numbers are shown as they stand, otherwise the sign is flipped and the page says so.

lolalytics filters games by each player's own rank, so champion A's page and champion B's page do not cover the same games. The page averages both perspectives (as DraftGap does) and lists both raw numbers.

## Layout

- `fetch/fetch.py` writes `site/data/*.json` and `site/img/`. Python standard library only.
- `site/index.html` reads the JSON. No build step.
- `.github/workflows/refresh.yml` runs the fetch on a schedule, keeps caches in the Actions cache and deploys `site/` to Pages.

Run locally:

    python -I fetch/fetch.py            # full run, about an hour
    python -I fetch/fetch.py --limit 5  # first 5 champions
    python -m http.server 8765 --bind 127.0.0.1 --directory site

## Disclaimer

This project isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
