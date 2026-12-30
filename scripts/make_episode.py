"""Turn a processed recording into an episode file + pull-request text.

  make_episode.py prepare WORKDIR   validate Claude's meta.json, choose names → plan.json
  make_episode.py finalize WORKDIR  write episodes/*.yml, transcripts, pr_body.md
"""
import json
import os
import shutil
import sys
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import make_art
from common import EPISODES_DIR, ROOT, SHOW_DIR, TRANSCRIPTS_DIR, load_config, save_episode, short_hash, slugify


def series_from_meta(meta, work, cfg):
    """Validate Claude's series choice; create the series (with its motif) if it is new."""
    s = meta.get("series") or {}
    slug = slugify(str(s.get("slug") or s.get("title_en") or ""))
    if not slug or slug == "episode":
        return None, None
    part = meta.get("part")
    part = int(part) if str(part).isdigit() else None
    motif = work / "motif.svg"
    motif_text = motif.read_text() if motif.exists() and "<svg" in motif.read_text() else None
    created = make_art.create_series(
        slug, str(s.get("title_en") or slug.replace("-", " ").title()),
        str(s.get("title_he") or ""), str(s.get("subtitle") or cfg["show"]["author"]), motif_text,
        s.get("palette"))
    print(f"Series: {slug} ({'new' if created else 'existing'}), part {part}")
    return slug, part


def prepare(work):
    cfg = load_config()
    src = json.loads((work / "source.json").read_text())
    meta = json.loads((work / "meta.json").read_text(), strict=False)

    title = " ".join(str(meta.get("title", "")).split())
    desc = str(meta.get("description", "")).strip()
    if not 3 <= len(title) <= 120:
        raise SystemExit(f"Claude's title is missing or too long: {title!r}")
    if not 10 <= len(desc) <= 4000:
        raise SystemExit("Claude's description is missing or too long")

    series, part = series_from_meta(meta, work, cfg)
    now = datetime.now(timezone.utc)
    date = now.strftime("%Y-%m-%d")
    slug = slugify(title)
    tag = short_hash(src["id"])
    plan = {
        "title": title,
        "description": desc,
        "notes": str(meta.get("notes_for_rabbi", "")).strip(),
        "guid": str(uuid.uuid4()),
        "pub_date": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "slug": f"{date}-{slug}",
        "audio_file": f"{cfg.get('file_prefix', 'ffts')}-{date}-{slug}-{tag}.mp3",
        # One archive item per year: creating many new items looks like spam to the archive.
        "archive_item": f"{cfg['hosts']['archive']['item_prefix']}-{now.year}",
        "series": series,
        "part": part,
    }
    (work / "plan.json").write_text(json.dumps(plan, indent=2))
    shutil.move(work / "episode.mp3", work / plan["audio_file"])
    print(json.dumps(plan, indent=2))


def finalize(work):
    cfg = load_config()
    src = json.loads((work / "source.json").read_text())
    plan = json.loads((work / "plan.json").read_text())
    stats = json.loads((work / "stats.json").read_text())
    audio_url = (work / "audio_url.txt").read_text().strip()
    mp3 = work / plan["audio_file"]

    TRANSCRIPTS_DIR.mkdir(exist_ok=True)
    for ext in ("txt", "srt"):
        shutil.copy(work / f"transcript.{ext}", TRANSCRIPTS_DIR / f"{plan['slug']}.{ext}")

    ep = {
        "guid": plan["guid"],
        "title": plan["title"],
        "description": plan["description"],
        "pub_date": plan["pub_date"],
        "episode_type": "full",
        "duration_seconds": stats["duration_seconds"],
        "audio": {
            "file": plan["audio_file"],
            "bytes": mp3.stat().st_size,
            "type": "audio/mpeg",
            "archive_item": plan["archive_item"],
        },
        "transcript": f"transcripts/{plan['slug']}.srt",
        "source": {
            "drive_file_id": src["id"],
            "drive_file_name": src["name"],
            "recorded": src["modtime"],
        },
        "processing": stats,
    }
    if plan.get("series"):
        ep["series"] = plan["series"]
        if plan.get("part"):
            ep["part"] = plan["part"]
    EPISODES_DIR.mkdir(exist_ok=True)
    ep_path = EPISODES_DIR / f"{plan['slug']}.yml"
    save_episode(ep, ep_path)
    make_art.episode_art(ep_path)

    mins = stats["duration_seconds"] // 60
    dup_file = work / "duplicate.json"
    dup = json.loads(dup_file.read_text()) if dup_file.exists() else None
    warning = (f"> [!WARNING]\n> **This looks like a duplicate** of `{dup['of']}` "
               f"({dup['score']:.0%} of the transcript matches). If it is, tap **Close pull request**.\n\n"
               if dup else "")
    notes = f"\n> **Notes from Claude:** {plan['notes']}\n" if plan["notes"] else ""
    site = cfg["site_url"].rstrip("/")
    rel = SHOW_DIR.relative_to(ROOT).as_posix()
    rel = f"{rel}/" if rel != "." else ""
    repo = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', 'JLC-source/FFDSP')}"
    branch = f"episode/{src['id']}"
    art = (f"\n<img src=\"https://raw.githubusercontent.com/{repo.split('github.com/')[1]}/{branch}/{rel}site/episode-art/{plan['slug']}.jpg\" width=\"360\" alt=\"Episode artwork\">\n"
           if plan.get("series") else "")
    auto = bool(cfg.get("auto_publish")) and not dup
    heading = "is live" if auto else "ready for your approval"

    change = """- ✏️ **Change something** (text or picture): write a comment that starts with `@claude`, for example
  `@claude make the picture show a shofar instead`, or
  `@claude make the title "Mayim Rabim: Love That Water Can't Extinguish"` or
  `@claude shorten the description and mention it is from the 5738 maamar`."""
    if auto:
        todo = f"""### What to do
Nothing. It was published automatically and shows up at {site}/feed.xml within a few minutes.
{change}
  The fix goes live by itself a few minutes after Claude finishes.
- 🗑️ **Take it down:** [delete the episode file]({repo}/delete/main/{rel}episodes/{plan['slug']}.yml) → **Commit changes**.
"""
    else:
        todo = f"""### What to do
- ✅ **Approve:** tap **Merge pull request** → **Confirm merge**. It goes live at {site}/feed.xml within a few minutes.
{change}
- ❌ **Reject:** tap **Close pull request**. Nothing is published. To redo it later,
  move the original recording from Drive “{cfg['drive']['done']}” back to “{cfg['drive']['inbox']}”.
"""
    body = f"""{warning}## 🎧 New {cfg['show']['title']} episode {heading}

**{plan['title']}**
{art}
{plan['description']}
{notes}
| | |
|---|---|
| ▶️ **Listen** | [{plan['audio_file']}]({audio_url}) |
| Length | {mins} min |
| Loudness | {stats['loudness_lufs']} LUFS (target −16) |
| Original file | `{src['name']}` (moved to Drive “{cfg['drive']['done']}”) |
| Transcript | [`transcripts/{plan['slug']}.txt`]({repo}/blob/episode/{src['id']}/{rel}transcripts/{plan['slug']}.txt) |

{todo}"""
    (work / "pr_body.md").write_text(body)
    (work / "auto_publish.txt").write_text("yes" if auto else "no")
    (work / "pr_title.txt").write_text(("⚠️ Duplicate? " if dup else "🎧 ") + plan["title"])
    print(body)


if __name__ == "__main__":
    {"prepare": prepare, "finalize": finalize}[sys.argv[1]](Path(sys.argv[2]))
