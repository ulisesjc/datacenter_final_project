"""Draws docs/figures/architecture.png — the system as built.

    python docs/architecture.py        (needs matplotlib)
"""
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

INK, INK2 = "#191919", "#666666"
EDGE = "#c2c2c2"
BLUE, BLUE_FILL = "#257de0", "#eef5fd"      # our code
ORANGE, ORANGE_FILL = "#f47230", "#fef3ec"  # Google Cloud services
GRAY_FILL = "#f6f6f6"                       # third-party software / infrastructure
WHITE = "#ffffff"
T, L = 8.8, 7.6                             # title / line font sizes

fig, ax = plt.subplots(figsize=(15, 8.2))
ax.set_xlim(0, 120)
ax.set_ylim(0, 66)
ax.axis("off")


def box(x, y, w, h, title, lines=(), fill=WHITE, edge=EDGE, lw=1.2, center=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.8",
                                facecolor=fill, edgecolor=edge, linewidth=lw))
    if center:
        top = y + h / 2 + 0.85 * len(lines)
        ax.text(x + w / 2, top, title, ha="center", va="center", fontsize=T, fontweight="bold", color=INK)
        for i, line in enumerate(lines):
            ax.text(x + w / 2, top - 1.9 * (i + 1), line, ha="center", va="center", fontsize=L, color=INK2)
    elif title:
        ax.text(x + 0.9, y + h - 1.0, title, ha="left", va="top", fontsize=T, fontweight="bold", color=INK)
        for i, line in enumerate(lines):
            ax.text(x + 0.9, y + h - 3.3 - i * 1.8, line, ha="left", va="top", fontsize=L, color=INK2)


def arrow(p, q, label=None, at=None, ha="center"):
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle="-|>", mutation_scale=11, color=INK, linewidth=1.3,
                                 shrinkA=1, shrinkB=1, zorder=5))
    if label:
        x, y = at if at else ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        ax.text(x, y, label, ha=ha, va="center", fontsize=7.6, color=INK, linespacing=1.15,
                bbox=dict(facecolor=WHITE, edgecolor="none", pad=1.0), zorder=6)


# ---- players' side
ax.text(9, 58.5, "Players' computers", ha="center", fontsize=T, color=INK2)
box(1, 45, 16, 11, "Web browser", ["Web page (HTML/JS):", "log in, create, start,", "stop, delete servers"],
    fill=GRAY_FILL)
box(1, 12, 16, 10, "Minecraft client", ["Java Edition 26.1.2", "or Mineflayer bots"], fill=GRAY_FILL)

# ---- the VM / cluster
box(25, 2.5, 72, 60.5, None, fill=WHITE, edge=ORANGE, lw=1.6)
ax.text(26, 61.2, "Google Compute Engine VM (e2-standard-4) running k3s Kubernetes",
        ha="left", va="center", fontsize=9.5, fontweight="bold", color=INK)
ax.text(26, 59.0, "Firewall: only the UI port and the game ports, only from allowed IPs",
        ha="left", va="center", fontsize=L, color=INK2)

# API pod
box(28, 31.5, 37, 25, "mc-api pod (1 replica)", fill=BLUE_FILL, edge=BLUE)
box(29.5, 46.6, 34, 6.2, "FastAPI REST API", ["serves the web page; shared-password login"], edge=BLUE)
box(29.5, 38.4, 16.5, 7.2, "Lifecycle workers", ["start, stop + archive,", "resume after restart"], edge=BLUE)
box(47, 38.4, 16.5, 7.2, "Idle reaper", ["every 60 s: count", "players, stop if idle"], edge=BLUE)
box(29.5, 32.6, 34, 5.1, "SQLite (on a persistent volume)", ["server status, ports, last activity, event log"],
    edge=BLUE)

# Kubernetes control plane
box(72, 40, 22, 16.5, "Kubernetes API", ["k3s control plane:", "schedules pods, runs", "probes, enforces limits.",
                                         "RBAC: the API may only", "touch its own namespace"], fill=GRAY_FILL)

# game server pod + service
box(28, 4.5, 66, 23, "Game server pod mc-<id>", ["one per running server"], fill=BLUE_FILL, edge=BLUE)
box(29.5, 13, 10.5, 8.5, "NodePort", ["service", "port 301xx"], fill=GRAY_FILL, center=True)
box(43, 12.5, 18, 9.5, "minecraft", ["itzg/minecraft-server", "Paper, RCON on :25575"], fill=GRAY_FILL, center=True)
box(64.5, 18.2, 28, 5.4, "restore (init container)", ["download and unpack the saved world"], edge=BLUE)
box(64.5, 11.4, 28, 5.4, "backup sidecar", ["archive the world and upload it"], edge=BLUE)
box(43, 5.5, 49.5, 4.2, None, fill=WHITE)
ax.text(67.75, 7.6, "shared volume /data: world files (deleted with the pod)", ha="center", va="center",
        fontsize=L, color=INK2)
for x, y_top in ((52, 12.5), (78.5, 11.4)):
    ax.plot([x, x], [9.7, y_top], color=EDGE, linewidth=1.2, zorder=1)

# ---- Cloud Storage
ax.text(110, 29.5, "Google Cloud", ha="center", fontsize=T, color=INK2)
box(101, 9, 18, 18.5, "Cloud Storage", ["bucket:", "worlds/<id>/", "   world.tar.gz", "   world.prev.tar.gz"],
    fill=ORANGE_FILL, edge=ORANGE)

# ---- arrows
arrow((17, 50.5), (29.5, 48.8), "HTTP :30080\nREST + fetch()", at=(22.6, 53.2))
arrow((17, 17), (29.5, 17.2), "Minecraft\nprotocol", at=(22.6, 20.2))
arrow((40, 17.2), (43, 17.2))
arrow((65, 49.5), (72, 49.5), "create,\ndelete,\nexec", at=(68.5, 45.6))
arrow((83, 40), (83, 27.5), "schedules,\nstarts pods", at=(83, 33.5))
arrow((58, 31.5), (58, 22), "RCON: player count, save-all", at=(59.2, 29.5), ha="left")
arrow((101, 21), (92.5, 21), "download", at=(96.8, 23.2))
arrow((92.5, 14.1), (101, 14.1), "upload\non stop", at=(96.8, 11.2))

# legend
lx = 25
for fill, edge, text in ((BLUE_FILL, BLUE, "our code / containers we built"),
                         (GRAY_FILL, EDGE, "third-party software"),
                         (ORANGE_FILL, ORANGE, "Google Cloud")):
    ax.add_patch(FancyBboxPatch((lx, 0.1), 2.2, 1.3, boxstyle="round,pad=0,rounding_size=0.3",
                                facecolor=fill, edgecolor=edge, linewidth=1.2))
    ax.text(lx + 3, 0.75, text, va="center", fontsize=L, color=INK2)
    lx += 24

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "figures", "architecture.png")
os.makedirs(os.path.dirname(out), exist_ok=True)
fig.savefig(out, dpi=200, bbox_inches="tight", facecolor=WHITE)
print(out)
