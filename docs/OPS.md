# Operations

Server: one small Debian VM, both instances on it. Names, ids and the SSH command are in the local `_/prod.md`.

| | test | prod |
|---|---|---|
| code | `/opt/pwb-test` (origin/main) | `/opt/pwb-prod` (tag `prod`) |
| config | `/etc/stand-bot/test.env` | `/etc/stand-bot/prod.env` |
| service | `stand-bot@test` | `stand-bot@prod` |
| state | `/var/lib/stand-bot/test.pickle` | `/var/lib/stand-bot/prod.pickle` |

## Release
```sh
git push                                  # CI: ruff + tests
sudo sh /opt/pwb-test/deploy/setup.sh test
# check on the test bot, then:
git tag -f prod && git push -f origin prod
sudo sh /opt/pwb-prod/deploy/setup.sh prod
```
Restart takes ~10 s; Telegram keeps updates meanwhile. Rollback: `sudo sh /opt/pwb-prod/deploy/setup.sh prod <commit>`, and if the state is the problem, restore `/var/lib/stand-bot/prod.pickle.bak` (saved by every deploy).

## New instance
`setup.sh <name>`, then `/etc/stand-bot/<name>.env` from `.env.example` (mode 640, group `standbot`), the service account key next to it, bot is admin of the group, the service account is editor of the sheet, `systemctl enable --now stand-bot@<name>`.

## Look
```sh
systemctl is-active stand-bot@prod
sudo journalctl -u stand-bot@prod --since -1h -o cat | grep -E "ERROR|WARNING"
```
`WARNING bot: Telegram: ...` — connection drops during polling, harmless. `Оновлення копії таблиці не вдалося` — Google did not answer; fine if rare.

## Fires
- **Bot is silent**: `systemctl status`, last log lines. Crash loop on start with a pickle error → move the pickle aside and restart (see "Pickle state" in ARCHITECTURE for what is lost).
- **Google is down**: the bot keeps answering from its copy; writes fail with a message to the person. Nothing to do.
- **A cell is wrong**: fix it in the sheet by hand (the bot sees it within 15 s); the `Журнал` tab and the sheet's version history show who did what.
- **Bad release**: rollback above. People can always fall back to writing to a coordinator.

## Backups
The sheet has Google's version history. Config and state: copy `/etc/stand-bot/` and `/var/lib/stand-bot/` to the owner's key folder after each change of config.
