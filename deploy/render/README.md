# FaceFree render server (a second worker)

The main server (facefree.studio) keeps the website, scheduler, database and file storage. A render server only makes videos. It reaches the main server's database and storage through a private WireGuard tunnel. Nothing on the render server is open to the internet.

How work is shared:
- Any idle server takes the next new video.
- A video's working files stay on the server that started it. **Try again** therefore waits for that server.
- If a server is silent for 30 minutes (`WORK_HOST_TAKEOVER_MINUTES`), its stopped or queued videos start over on another server. They are made again from the beginning, and the customer is still charged only one credit.
- YouTube uploads and character drawings always run on the main server (`WORKER_JOB_KINDS=generate,cartoon` on render servers).
- Admin › Health lists every worker with its `host` (`main`, `render2`, …).

| | |
|---|---|
| Main server | tunnel address `10.77.0.1`, `WORKER_HOST=main` (the default, nothing to set) |
| First render server | tunnel address `10.77.0.2`, `WORKER_HOST=render2` (the compose default) |
| More render servers | `10.77.0.3` + `WORKER_HOST=render3`, and so on |

## 1. Buy the server (you)

A Hostinger VPS **KVM 2** (2 vCPU, 8 GB) matches the main server and makes one video at a time. A **KVM 4** (4 vCPU, 16 GB) renders faster: set `WORKER_CPUS=3.6` and `WORKER_MEM=8g` in step 5. Use Ubuntu 24.04 with Docker, and add the same SSH key (`~/.ssh/facefree_deploy_ed25519`). Below, `MAIN` is the main server's IP (179.197.84.111) and `RENDER` is the new one's.

In the hPanel firewall (if it is on), allow **UDP 51820** on the main server. The render server needs only SSH.

## 2. Tunnel keys (each server makes its own; only public keys move)

From the laptop (PowerShell, in the project folder), copy the scripts to both servers:

```powershell
scp -i $env:USERPROFILE\.ssh\facefree_deploy_ed25519 deploy/render/wireguard.sh root@MAIN:/tmp/
scp -i $env:USERPROFILE\.ssh\facefree_deploy_ed25519 deploy/render/wireguard.sh deploy/render/deploy_render.sh root@RENDER:/tmp/
```

On each server, print its public key:

```bash
bash /tmp/wireguard.sh key
```

On the main server (paste the RENDER server's public key):

```bash
bash /tmp/wireguard.sh main <RENDER_PUBLIC_KEY> 10.77.0.2
```

On the render server (paste the MAIN server's public key):

```bash
bash /tmp/wireguard.sh render <MAIN_PUBLIC_KEY> MAIN 10.77.0.2
```

It ends with "Tunnel to the main server works."

## 3. Open the database and storage to the tunnel (main server)

```bash
cd /opt/facefree
docker compose -f deploy/production/docker-compose.prod.yml -f deploy/production/docker-compose.render-link.yml --env-file deploy/production/.env.production up -d render-link
touch deploy/production/.render-link        # later deploys keep render-link running
docker logs --tail 5 facefree-prod-render-link-1
```

The ports listen only on `10.77.0.1`. The tunnel's firewall rule drops anything for that address that did not come through the tunnel. Check from the render server that the main server's PUBLIC IP stays closed (it must time out or be refused):

```bash
nc -vz -w 5 MAIN 5432
```

## 4. Code and settings on the render server

Use the same `ff.tar` that is deployed on the main server (deploy the main server first; only it runs migrations). From the laptop (PowerShell):

```powershell
scp -i $env:USERPROFILE\.ssh\facefree_deploy_ed25519 ff.tar root@RENDER:/tmp/ff.tar
ssh -i $env:USERPROFILE\.ssh\facefree_deploy_ed25519 root@RENDER mkdir -p /opt/facefree/deploy/render
```

Copy the main server's settings straight across. The secrets pass through memory only and are never saved on the laptop. The copy runs through `cmd /c` because PowerShell 5.1 changes bytes in pipes. It uses no inner quotes because PowerShell strips them.

```powershell
cmd /c "ssh -i %USERPROFILE%\.ssh\facefree_deploy_ed25519 root@MAIN cat /opt/facefree/deploy/production/.env.production | ssh -i %USERPROFILE%\.ssh\facefree_deploy_ed25519 root@RENDER dd of=/opt/facefree/deploy/render/.env.render status=none"
ssh -i $env:USERPROFILE\.ssh\facefree_deploy_ed25519 root@RENDER chmod 600 /opt/facefree/deploy/render/.env.render
```

## 5. Start it (render server)

```bash
bash /tmp/deploy_render.sh <commit>
```

For a KVM 4, run `export WORKER_CPUS=3.6 WORKER_MEM=8g` first, or put both in `/opt/facefree/deploy/render/.env` (Compose reads that file for `${…}` values).

Check:
- `docker logs --tail 20 facefree-render-link-1` shows `"decision": "open"` lines once the worker connects.
- `docker logs --tail 50 facefree-render-worker-1` shows no "Refusing to start".
- Admin › Health on facefree.studio lists a worker with host `render2`.

Then make two videos at once. One should run on each server.

## Later deploys

1. Deploy the main server as usual (`deploy_from_tar.sh`).
2. Copy the same `ff.tar` and run `bash /tmp/deploy_render.sh <commit>` on each render server.

A video rendering during a deploy is interrupted, just as on the main server. Deploy when Admin shows the server idle.

When you change `.env.production` on the main server, copy it again (step 4) and run `docker compose -f deploy/render/docker-compose.render.yml up -d` on the render server.

## Remove a render server

1. Stop its worker: `docker compose -f deploy/render/docker-compose.render.yml down`.
2. Its videos move to the main server after 30 minutes, starting over.
3. On the main server, delete its `[Peer]` block in `/etc/wireguard/wg0.conf` and run `systemctl restart wg-quick@wg0`.
