# Working on g11

This repo is public, and g11 runs from it at `/DATA/homelab`. Change files here, never a copy somewhere else.

## Look at the live server first

The repo says how things should run. Before you answer or change anything, check what is really running with `docker ps`, `docker inspect` and the logs. If the two differ, tell the owner and don't guess which one is right.

## Where things go

- `apps/<name>/` holds everything for one app: `compose.yml`, `.env.example`, settings, scripts and timers.
- `system/` holds what isn't an app. Copies live in `/etc` and `/usr/local`, so a change here does nothing until `scripts/install --apply` copies it there.
- App data and real `.env` files stay in `/DATA/AppData/<name>/`. Use full paths to them.
- `jellyfin` keeps its data in `jellyfin-12-rc2`, and `metube` in a folder with a space at the end of its name. Both are live.

## What the files can't show

- `steamadd`, `steamlist`, `steamremove` and `steamrm` are links to `steam-specials-ignore-manager`.
- `ytadd`, `ytlist`, `ytremove` and `ytrm` are links to `youtube-channel-manager`.
- `scripts/install` copies the scripts, timers and `system/` files into place, and its lists show where each one goes. It shows the differences first and copies with `--apply`. Run it with `sudo` for `/etc` and `/usr/local`, and without for the home folder.
- `.bashrc` loads `~/.config/homelab/shell.sh`. `caddyapply` checks the Caddyfile here, copies it and reloads Caddy.
- Caddy and the Seerr timer read `/etc/homelab.env`. `system/homelab.env.example` lists what goes in it.
- The firewall rules stay on the server on purpose: `ufw` keeps its own, and the ones for Docker are in `/usr/local/sbin/homelab-docker-firewall`. The port list is `~/.config/homelab-ports/services.conf`. Never commit any of them.
- These are only examples and are changed by hand: `system/network` for `/etc/netplan`, `system/storage/fstab.example` for `/etc/fstab`, and `system/sudoers.example` for `/etc/sudoers.d`, where the server splits it over four files. `system/packages.txt` lists what to install first, plus `micro` from snap.
- Settings made inside an app, such as Uptime Kuma checks, AdGuard Home lists or Sonarr profiles, stay in that app's data.
- Coolify writes its own files in `/data/coolify`. Don't edit them by hand.
- `apps/home-assistant/pc/` runs on the desktop PC, not here. After a change, copy it there and run `setup.ps1` again.
- Better ZCP keeps its game servers in `/opt/zomboid-panel`. It looks like an old install, but it is in use.
- Tailscale Serve sends its main HTTPS address to T3 Code on port 3773, 9444 to port 3200 and 9445 to Byparr on 8191.

## Never commit

- Passwords, keys, tokens or password hashes
- Web addresses, IP addresses, phone numbers or device addresses. Use `${DOMAIN}`, `${LAN_IP}` and `${TAILNET_IP}`
- App data, databases, exports or backups

If an app can only keep a secret inside its settings file, commit an example file without it.

## Making a change

1. Pin the exact image version when you add or update an app. MeTube stays on `latest` because it needs frequent fixes.
2. Run `scripts/check`. To run it before every commit, use `git config core.hooksPath .githooks` once in each new clone.
3. Open a pull request. Very small changes, such as a version bump or a typo, can go straight to `main`.
4. Restart only the app you changed: `docker compose up -d` in its folder.
5. Add or remove the app in `README.md` when the list changes.

Ask the owner before you restart Jellyfin, Immich or Staaash, and make a backup first. Never run `git clean` here.
