"""librarian CLI — plan / apply / undo over the music library.

The whole flow is reversible and dry-run-first:

    librarian plan  <library-root>      # review a plan (no changes)
    librarian apply <plan.json>         # execute a reviewed plan (journaled)
    librarian undo  <run-id>            # reverse a run completely
    librarian runs                      # list applied runs
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Optional

import typer

from . import ai
from .cleanup import build_cleanup_plan
from .engine import DbSwapError, EngineError, PartialApplyError, apply_plan, undo_run
from .inbox import InboxError, build_inbox_plan
from .journal import APPLIED, DONE, list_runs
from .metadata import read_meta
from .model import Plan
from .organize import OrganizeError, OrganizeSpec, build_organize_plan
from .paths import audio_files, db_runs_dir, default_runs_dir
from .planner import build_plan
from .retag import TagProposal, build_retag_plan
from .setplan.spec import parse_journey as _parse_journey
from .tags import WRITABLE_EXTS

app = typer.Typer(
    help="Reversible DJ-library organiser: plan, apply, undo. Dry-run by default.",
    no_args_is_help=True,
)


def _resolve_runs_dir(runs_dir: Optional[Path], library_root: Optional[Path] = None) -> Path:
    """The runs dir to use: an explicit --runs-dir, else the shared default
    (outside the library, one place for every run — see paths.default_runs_dir)."""
    return runs_dir.absolute() if runs_dir else default_runs_dir(library_root)


def _require_cue_safety(plan: Plan, no_rekordbox: bool) -> None:
    """Refuse to apply file moves that would strand rekordbox cues, unless the
    user explicitly opts out. Any moved/quarantined track rekordbox knows about
    keeps its hot cues, memory cues and playlist entries only if the collection
    XML is rewritten to the new path — so cue-safety is opt-OUT, never silent."""
    if plan.actions and plan.rekordbox_xml is None and not no_rekordbox:
        typer.secho(
            f"\nRefused: {len(plan.actions)} file(s) would move with NO rekordbox XML.\n"
            "Their hot cues, memory cues and playlist entries would point at dead paths.\n"
            "Export your collection (rekordbox → File → Export Collection in xml format),\n"
            "then re-run with  --rekordbox-xml <collection.xml>  to keep cues in sync —\n"
            "or pass  --no-rekordbox  if this library isn't in rekordbox.",
            fg="red", err=True,
        )
        raise typer.Exit(1)


def _rel(path: Path, root: Path) -> str:
    """Display ``path`` relative to ``root`` when possible, else absolute."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _print_plan(plan: Plan) -> None:
    if not plan.actions and not plan.tag_edits:
        typer.echo("No changes proposed — the library is already clean.")
        return
    root = plan.library_root
    if plan.actions:
        typer.echo(f"\nPlan for {root}  ({len(plan.actions)} actions)")
        if plan.rekordbox_xml:
            typer.echo(f"rekordbox XML to rewrite: {plan.rekordbox_xml}")
        typer.echo("")
        for i, a in enumerate(plan.actions, 1):
            tag = typer.style(f"[{a.kind}]", fg="yellow" if a.kind == "quarantine" else "cyan")
            typer.echo(f"{i:>3} {tag} {_rel(a.src, root)}")
            typer.echo(f"      -> {_rel(a.dest, root)}")
            typer.echo(f"      reason: {a.reason}")
    if plan.tag_edits:
        typer.echo(f"\nTag repairs for {root}  ({len(plan.tag_edits)} files)\n")
        for i, t in enumerate(plan.tag_edits, 1):
            tag = typer.style("[retag]", fg="magenta")
            typer.echo(f"{i:>3} {tag} {_rel(t.path, root)}")
            for field, value in t.fields.items():
                typer.echo(f"      {field} → {value!r}")
            typer.echo(f"      reason: {t.reason}")


def _parse_bpm_range(s: str) -> tuple[int, int] | None:
    """'108-128' -> (108, 128); '' -> None; anything else -> BadParameter."""
    s = (s or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{2,3})\s*-\s*(\d{2,3})", s)
    if not m or int(m.group(1)) > int(m.group(2)):
        raise typer.BadParameter("expected LO-HI, e.g. 108-128", param_hint="--bpm-range")
    return int(m.group(1)), int(m.group(2))


@app.command()
def plan(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root to scan")],
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="rekordbox collection XML to keep in sync")] = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the reviewable plan JSON")] = Path("plan.json"),
) -> None:
    """Scan the library and write a reviewable plan. Makes NO changes."""
    p = build_plan(library_root.absolute(), rekordbox_xml.absolute() if rekordbox_xml else None)
    _print_plan(p)
    out.write_text(json.dumps(p.to_dict(), indent=2), encoding="utf-8")
    typer.echo(f"\nDry run — nothing changed. Plan written to {out}")
    if p.actions:
        typer.echo(f"Review it, then:  librarian apply {out}")


@app.command()
def cleanup(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root to scan")],
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="rekordbox collection XML to keep in sync")] = None,
    organize: Annotated[bool, typer.Option("--organize/--no-organize", help="File tracks into Genre/ folders")] = True,
    out: Annotated[Path, typer.Option("--out", help="Where to write the reviewable plan JSON")] = Path("plan.json"),
    report_out: Annotated[Path, typer.Option("--report", help="Where to write the cleanup report")] = Path("cleanup-report.md"),
) -> None:
    """Deep-clean scan: dedupe, rename to Artist - Title, refile by genre. NO changes."""
    p, report = build_cleanup_plan(
        library_root.absolute(),
        organize_by_genre=organize,
        rekordbox_xml=rekordbox_xml.absolute() if rekordbox_xml else None,
    )
    _print_plan(p)
    out.write_text(json.dumps(p.to_dict(), indent=2), encoding="utf-8")
    report_out.write_text(report.render(), encoding="utf-8")
    typer.echo(f"\nDry run — nothing changed. Plan: {out}   Report: {report_out}")
    if p.actions:
        typer.echo(f"Review both, then:  librarian apply {out}")


@app.command()
def organise(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root (or USB) to organise")],
    apply: Annotated[bool, typer.Option("--apply", help="Apply the REVIEWED plans from --out (gated; default dry-run holds everything)")] = False,
    acoustid_key: Annotated[Optional[str], typer.Option("--acoustid-key", help="AcoustID key (else env ACOUSTID_API_KEY or ~/DJ/.acoustid-key); improves identity on junk filenames")] = None,
    classify: Annotated[Optional[bool], typer.Option("--classify/--no-classify", help="AI-classify into genres. Unset = auto (on when a key is present); --no-classify forces the paid pass OFF even with a key")] = None,
    out_dir: Annotated[Path, typer.Option("--out", help="Where to write (dry-run) / read (--apply) the plans + report")] = Path("organise-run"),
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="rekordbox XML to keep in sync")] = None,
    no_rekordbox: Annotated[bool, typer.Option("--no-rekordbox", help="Apply file moves even without a rekordbox XML (cues for moved tracks WILL break)")] = False,
) -> None:
    """Organise a library/USB: identify → dedup v2 → classify → reviewable plans.

    Dry-run by default (holds everything, writing dedup-plan.json + reorg-plan.json
    to --out). With an AcoustID key it fingerprints, identifies the real track, and
    classifies into the genre buckets; without one it dedups and does a
    deterministic folder migration, flagging the rest for the AI pass. `--apply`
    executes the plans you REVIEWED in --out (it re-reads them, never recomputes),
    via the undo journal.
    """
    from . import identity as idmod
    from .organise import (build_dedup_plan, build_reorg_plan, build_usb_playlists,
                           read_usb_ratings)
    from .organise import organise as run_organise

    root = library_root.absolute()
    rbx = rekordbox_xml.absolute() if rekordbox_xml else None
    key = acoustid_key or idmod.get_api_key()
    # --classify/--no-classify is a real three-state: unset = auto (on when an
    # AcoustID key is present), --classify forces the paid AI pass on, --no-classify
    # forces it OFF even with a key (the key only improves identity; classification
    # is a separate, paid step).
    run_ai = classify if classify is not None else bool(key)
    is_usb = (root / "PIONEER" / "rekordbox" / "export.pdb").exists()

    if apply and not is_usb:
        # Apply the plans EXACTLY as reviewed: read them back from --out rather than
        # recomputing, so what moves is what you saw (and there is no AcoustID /
        # Anthropic re-spend). If the library drifted since the review, the engine's
        # preflight refuses rather than silently moving different files.
        dplan_path, rplan_path = out_dir / "dedup-plan.json", out_dir / "reorg-plan.json"
        if not (dplan_path.exists() and rplan_path.exists()):
            typer.secho(
                f"No reviewed plans in {out_dir}/. Run  librarian organise {root}  first "
                "(dry-run), review dedup-plan.json + reorg-plan.json, then re-run with --apply.",
                fg="red", err=True)
            raise typer.Exit(1)
        dplan = Plan.from_dict(json.loads(dplan_path.read_text(encoding="utf-8")))
        rplan = Plan.from_dict(json.loads(rplan_path.read_text(encoding="utf-8")))
        for plan in (dplan, rplan):
            _require_cue_safety(plan, no_rekordbox)
        runs_dir = default_runs_dir(root)
        for name, plan in (("dedup", dplan), ("reorg", rplan)):
            if not plan.actions:
                continue
            try:
                j = apply_plan(plan, runs_dir.absolute(), backup=True)
            except PartialApplyError as exc:
                typer.secho(f"\n{name} apply FAILED partway — the library is partially changed.",
                            fg="red", err=True)
                typer.secho(f"Run {exc.run_id} is recorded and undoable:  "
                            f"librarian undo {exc.run_id}", fg="yellow", err=True)
                raise typer.Exit(1)
            except EngineError as exc:
                typer.secho(f"Refused to apply {name} (nothing changed): {exc}", fg="red", err=True)
                raise typer.Exit(1)
            typer.echo(f"  applied {name}: "
                       f"{sum(1 for a in j.actions if a.status == DONE)} ({j.run_id})")
        typer.echo(f"Undo with:  librarian undo <run-id>  (runs dir: {runs_dir})")
        return

    typer.echo(f"Organising {root} — {'guest USB' if is_usb else 'library'} · "
               f"identity: {'AcoustID' if key else 'tags/filename (no key)'} · "
               f"classify: {'on' if run_ai else 'off'}")
    res = run_organise(root, key=key, run_ai=run_ai)
    out_dir.mkdir(parents=True, exist_ok=True)

    if is_usb:
        # Guest USB: write importable .m3u8 per bucket; never touch the stick's pdb.
        ratings = read_usb_ratings(root)
        summ = build_usb_playlists(res, out_dir, ratings=ratings)
        d = res.dedup
        typer.echo(f"  files {res.total} → keepers {d['unique_keepers']} · "
                   f"dupes {d['drops']} (versions kept {d['distinct_versions_kept']}) · "
                   f"review {d['review']}")
        _echo_review(res.review)
        typer.echo(f"  {summ['playlists']} importable playlists → {out_dir}")
        typer.echo("Import the .m3u8 into rekordbox → assign to a fresh stick → export. "
                   "Nothing on this stick was modified.")
        if apply:
            typer.echo("(A USB is import-only — there is nothing to --apply.)")
        return

    dplan = build_dedup_plan(root, res.dup_groups, rekordbox_xml=rbx)
    rplan = build_reorg_plan(res, rekordbox_xml=rbx)
    (out_dir / "dedup-plan.json").write_text(json.dumps(dplan.to_dict(), indent=2), encoding="utf-8")
    (out_dir / "reorg-plan.json").write_text(json.dumps(rplan.to_dict(), indent=2), encoding="utf-8")
    d = res.dedup
    typer.echo(f"  files {res.total} → keepers {d['unique_keepers']} · drops {d['drops']} "
               f"(versions kept {d['distinct_versions_kept']}) · review {d['review']}")
    (out_dir / "dedup-review.json").write_text(json.dumps(
        [{"file": str(r.file.path), "against": str(r.against.path), "reason": r.reason}
         for r in res.review], indent=2), encoding="utf-8")
    _echo_review(res.review)
    reorg_line = f"  reorg relocations {res.reorg_actions}"
    if res.used_ai:
        if res.unclassified:
            reorg_line += f" · unclassified {res.unclassified} (no AI genre — left in place)"
    else:
        reorg_line += f" · needs AI pass {res.needs_ai}"
    typer.echo(reorg_line)
    typer.echo(f"  plans → {out_dir}/dedup-plan.json, {out_dir}/reorg-plan.json "
               f"(possible duplicates: {out_dir}/dedup-review.json)")
    if (dplan.actions or rplan.actions) and rbx is None:
        typer.secho("  ⚠ no --rekordbox-xml given — pass one before --apply to keep cues "
                    "in sync (or --no-rekordbox to override).", fg="yellow")
    typer.echo("\nDry run — nothing moved. Review the plans, then re-run with --apply.")


def _echo_review(review: list, limit: int = 20) -> None:
    """Print the possible duplicates the engine would not quarantine."""
    if not review:
        return
    typer.echo(f"  {len(review)} possible duplicate(s) kept for you to check "
               "(never quarantined):")
    for r in review[:limit]:
        typer.echo(f"    {r.file.path}\n      vs {r.against.path}\n      {r.reason}")
    if len(review) > limit:
        typer.echo(f"    … and {len(review) - limit} more")


@app.command()
def setplan(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root")],
    minutes: Annotated[int, typer.Option("--minutes", help="Set length in minutes")] = 90,
    journey: Annotated[str, typer.Option("--journey", help="Genre blocks, e.g. 'amapiano:60,afrobeats:40'")] = "",
    arc: Annotated[str, typer.Option("--arc", help="Energy arc: warmup|build|peak|closing|journey")] = "peak",
    freshness: Annotated[float, typer.Option("--freshness", help="0=proven bangers … 1=surface the unplayed")] = 0.3,
    harmonic: Annotated[str, typer.Option("--harmonic", help="strict|loose|off")] = "loose",
    must: Annotated[list[str], typer.Option("--must", help="Must-play track query (repeatable)")] = [],
    avoid: Annotated[list[str], typer.Option("--avoid", help="Track/artist/genre to exclude (repeatable)")] = [],
    opener: Annotated[Optional[str], typer.Option("--opener", help="Force this track first")] = None,
    out_dir: Annotated[Path, typer.Option("--out", help="Where to write the plan + exports")] = Path("setplan-run"),
    bpm_range: Annotated[str, typer.Option("--bpm-range", help="Hard BPM filter, e.g. 108-128")] = "",
    allow_low_bitrate: Annotated[bool, typer.Option("--allow-low-bitrate", help="Include <320kbps files")] = False,
    tracks_per_hour: Annotated[int, typer.Option("--tracks-per-hour", help="Slot density")] = 20,
    beam: Annotated[int, typer.Option("--beam", help="Beam width (1 = greedy)")] = 8,
    seed: Annotated[Optional[int], typer.Option("--seed", help="Reroll seed (reproducible)")] = None,
    export: Annotated[str, typer.Option("--export", help="Comma list: m3u8,md,xml")] = "m3u8,md",
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="Collection XML (needed for xml export)")] = None,
    playlist_name: Annotated[Optional[str], typer.Option("--playlist-name", help="Playlist name for xml export")] = None,
) -> None:
    """Build an ordered set from the library — harmonic + BPM + energy arc + your own play history.

    Read-only: reads tags + rekordbox/USB play history, writes a plan and exports. Moves nothing.
    """
    from .setplan.spec import ARC_NAMES, GigSpec
    from .setplan.search import build_set
    from .setplan.export import to_m3u8, to_markdown

    if arc not in ARC_NAMES:
        raise typer.BadParameter(f"unknown arc {arc!r} — one of: {', '.join(ARC_NAMES)}",
                                 param_hint="--arc")
    if harmonic not in ("strict", "loose", "off"):
        raise typer.BadParameter("must be strict, loose or off", param_hint="--harmonic")

    fmts = {f.strip() for f in export.split(",") if f.strip()}
    if not fmts <= {"m3u8", "md", "xml"}:
        raise typer.BadParameter("choose from m3u8, md, xml", param_hint="--export")
    if "xml" in fmts and rekordbox_xml is None:
        raise typer.BadParameter("xml export needs --rekordbox-xml <collection.xml>",
                                 param_hint="--export")

    root = library_root.absolute()
    # Best-effort history: read every mounted CDJ stick; degrade to none if unavailable.
    sessions: list[list[str]] = []
    try:
        from . import pulse_usb
        for vol in pulse_usb.find_usbs():
            sess, _meta, _fmts = pulse_usb.read_stick(vol)
            sessions.extend(s["tracks"] for s in sess if s.get("tracks"))
    except Exception:
        pass  # history is optional; the engine works without it

    spec = GigSpec(minutes=minutes, journey=_parse_journey(journey), arc=arc,
                   freshness=freshness, harmonic=harmonic, must_play=list(must),
                   avoid=list(avoid), opener=opener, seed=seed,
                   bpm_range=_parse_bpm_range(bpm_range),
                   allow_low_bitrate=allow_low_bitrate, tracks_per_hour=tracks_per_hour)
    runs_dir = default_runs_dir(root)
    typer.echo(f"Prepping {minutes}min {arc} set from {root} · history: {len(sessions)} past set(s)")
    from .setplan import store
    cands, follows = store.load_pool_cached(root, runs_dir / "setplan-pool.json", sessions=sessions)
    plan = build_set(cands, spec, follows=follows, beam_width=max(1, beam))
    for q in plan.unmatched:
        typer.secho(f"⚠ no match for {q!r} — not in the candidate pool "
                    "(check spelling; it may be filtered by genre or bitrate)", fg="yellow")
    if not plan.slots:
        typer.secho("No candidates matched — loosen the journey/BPM filters.", fg="yellow")
        raise typer.Exit(1)

    for s in plan.slots:
        c = s.candidate
        key = f"{c.camelot[0]}{c.camelot[1]}" if c.camelot else "--"
        bpm = f"{int(c.bpm)}" if c.bpm else "--"
        typer.echo(f"{s.index + 1:>2} +{int(s.clock_min):>3}m  {c.artist} - {c.title}  [{bpm} {key}]")
        typer.echo(f"      {s.reason}")

    plan_id = store.save_plan(plan, runs_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if "m3u8" in fmts:
        to_m3u8(plan, out_dir / "set.m3u8")
    if "md" in fmts:
        to_markdown(plan, out_dir / "set.md")
    if "xml" in fmts:
        from .setplan.export import to_rekordbox_xml
        added, entries = to_rekordbox_xml(plan, rekordbox_xml, out_dir / "setplan.rekordbox.xml",
                                          playlist_name or f"setplan {plan_id}")
        typer.echo(f"rekordbox: {entries} playlist entries ({added} new tracks) → {out_dir}/setplan.rekordbox.xml")
    typer.echo(f"\nplan {plan_id} saved → {runs_dir}/setplan-{plan_id}.json")
    typer.echo(f"Exports → {out_dir}  (nothing in the library was changed)")


@app.command()
def organize(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root to scan")],
    instruction: Annotated[Optional[str], typer.Argument(help="Plain-English request, e.g. 'put all Avicii in Festival/ and quarantine the _spotdown rips'")] = None,
    spec_file: Annotated[Optional[Path], typer.Option("--spec", exists=True, dir_okay=False, help="Replay a saved rule-set JSON instead of calling the AI (no API key needed)")] = None,
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="rekordbox collection XML to keep in sync")] = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the reviewable plan JSON")] = Path("plan.json"),
    report_out: Annotated[Path, typer.Option("--report", help="Where to write the organize report")] = Path("organize-report.md"),
    save_spec: Annotated[Optional[Path], typer.Option("--save-spec", help="Also save the inferred rule-set here (replay later with --spec)")] = None,
) -> None:
    """Organize the library from a plain-English instruction (AI). Dry-run.

    Claude turns your request into a small rule-set; the rules are applied
    deterministically and shown as a reviewable plan — nothing changes until you
    `librarian apply`. The AI only authors rules; it never touches files. Use
    --spec to replay a saved rule-set with no API call. (`cleanup` is the
    non-AI deep-clean.)
    """
    root = library_root.absolute()
    if spec_file:
        try:
            spec = OrganizeSpec.from_dict(json.loads(spec_file.read_text(encoding="utf-8")))
        except (OrganizeError, ValueError) as exc:
            typer.secho(f"Bad spec file: {exc}", fg="red", err=True)
            raise typer.Exit(1)
    else:
        if not instruction:
            typer.secho("Give an instruction, or replay one with --spec.", fg="red", err=True)
            raise typer.Exit(1)
        if not ai.is_available():
            typer.secho(
                "AI organize needs the Anthropic API: set ANTHROPIC_API_KEY and "
                "install the extra (pip install -e '.[ai]').\nThe non-AI equivalent "
                "is:  librarian cleanup",
                fg="red", err=True,
            )
            raise typer.Exit(1)
        files = audio_files(root)
        genres = sorted({m.genre for m in (read_meta(p) for p in files) if m.genre})
        try:
            spec = ai.infer_spec(instruction, sample_names=[p.name for p in files[:80]], genres=genres)
        except ai.AIError as exc:
            typer.secho(f"AI request failed: {exc}", fg="red", err=True)
            raise typer.Exit(1)

    try:
        plan, report_md = build_organize_plan(
            root, spec, rekordbox_xml.absolute() if rekordbox_xml else None
        )
    except OrganizeError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)

    if spec.summary:
        typer.secho(f"Interpreted as: {spec.summary}", fg="cyan")
    _print_plan(plan)
    out.write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
    report_out.write_text(report_md, encoding="utf-8")
    if save_spec:
        save_spec.write_text(json.dumps(spec.to_dict(), indent=2), encoding="utf-8")
        typer.echo(f"Saved rule-set: {save_spec}  (replay with --spec)")
    typer.echo(f"\nDry run — nothing changed. Plan: {out}   Report: {report_out}")
    if plan.actions:
        typer.echo(f"Review it, then:  librarian apply {out}")


def _propose_in_batches(candidates, metas, instruction, batch_size):
    """Run ai.propose_tags over ``candidates`` in chunks (one AI call each), mapping
    each chunk's per-index suggestions back to the right file. Resilient: a failed
    batch is skipped with a warning so a long run never loses prior work."""
    batch_size = max(1, min(batch_size, 85))  # >85 risks truncating the JSON reply
    proposals: list[TagProposal] = []
    total = -(-len(candidates) // batch_size)
    for b, start in enumerate(range(0, len(candidates), batch_size), 1):
        chunk = candidates[start:start + batch_size]
        tracks = [
            {"index": i, "filename": p.name, "artist": metas[p].artist,
             "title": metas[p].title, "genre": metas[p].genre}
            for i, p in enumerate(chunk)
        ]
        typer.echo(f"  AI batch {b}/{total} ({len(chunk)} files)…")
        try:
            suggestions = ai.propose_tags(tracks, instruction=instruction)
        except ai.AIError as exc:
            typer.secho(f"    batch {b} failed: {exc} — skipped", fg="yellow", err=True)
            continue
        for s in suggestions:
            if 0 <= s.index < len(chunk) and s.fields:
                proposals.append(TagProposal(
                    path=chunk[s.index], fields=s.fields,
                    confidence=s.confidence, reason=s.note))
    return proposals


@app.command()
def retag(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root to scan")],
    instruction: Annotated[Optional[str], typer.Argument(help="Optional guidance, e.g. 'set genre to Amapiano for the SA artists'")] = None,
    spec_file: Annotated[Optional[Path], typer.Option("--spec", exists=True, dir_okay=False, help="Replay saved proposals JSON instead of calling the AI (no API key needed)")] = None,
    limit: Annotated[int, typer.Option("--limit", help="Max files to process, untagged-first (0 = all that need tags)")] = 0,
    batch_size: Annotated[int, typer.Option("--batch-size", help="Files per AI call (max 85)")] = 60,
    all_files: Annotated[bool, typer.Option("--all-files", help="Also re-tag files that already have artist+title (normalise everything)")] = False,
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="rekordbox XML to keep in sync (retag doesn't move files, so paths are unaffected)")] = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the reviewable plan JSON")] = Path("plan.json"),
    report_out: Annotated[Path, typer.Option("--report", help="Where to write the tag-repair report")] = Path("retag-report.md"),
    save_spec: Annotated[Optional[Path], typer.Option("--save-spec", help="Save the proposals here (replay later with --spec)")] = None,
) -> None:
    """Repair messy/missing tags from filenames (AI). Dry-run.

    Claude proposes clean artist/title/genre from each file's name + current tags;
    the changes are shown as a reviewable plan and only written on `librarian
    apply` (and fully reversible with `undo`). The AI never touches files, and
    musical key/BPM are never written. Use --spec to replay saved proposals with
    no API call.
    """
    root = library_root.absolute()
    if spec_file:
        if instruction:
            typer.secho("--spec replays saved proposals; the instruction is ignored.", fg="yellow")
        try:
            raw = json.loads(spec_file.read_text(encoding="utf-8"))
            proposals = [TagProposal.from_dict(d) for d in raw]
        except (ValueError, KeyError, TypeError) as exc:
            typer.secho(f"Bad spec file: {exc}", fg="red", err=True)
            raise typer.Exit(1)
    else:
        if not ai.is_available():
            typer.secho(
                "AI retag needs the Anthropic API: set ANTHROPIC_API_KEY and "
                "install the extra (pip install -e '.[ai]').\nOr feed proposals "
                "with --spec for a no-API repair.",
                fg="red", err=True,
            )
            raise typer.Exit(1)
        files = audio_files(root)
        if not files:
            typer.echo("No audio files found.")
            raise typer.Exit(0)
        typer.echo(f"Scanning {len(files)} files…")
        metas = {p: read_meta(p) for p in files}
        # Default: only files actually missing artist/title (the real mess, and the
        # cheap high-value pass). --all-files also normalises already-tagged ones.
        if all_files:
            candidates = sorted(files, key=lambda p: p.name.lower())
        else:
            candidates = sorted(
                (p for p in files if not metas[p].has_artist_title),
                key=lambda p: p.name.lower(),
            )
        # Skip formats we can't tag-write (WAV/AIFF) before spending AI on them.
        taggable = [p for p in candidates if p.suffix.lower() in WRITABLE_EXTS]
        if len(taggable) < len(candidates):
            typer.secho(
                f"Skipping {len(candidates) - len(taggable)} file(s) whose format "
                f"can't be tag-written (e.g. WAV).", fg="yellow",
            )
        candidates = taggable
        if limit > 0:
            candidates = candidates[:limit]
        if not candidates:
            typer.echo("Nothing to retag — every file already has artist + title "
                       "(use --all-files to normalise everything).")
            raise typer.Exit(0)
        typer.echo(f"Proposing tags for {len(candidates)} file(s) "
                   f"in batches of {min(batch_size, 85)}…")
        proposals = _propose_in_batches(candidates, metas, instruction, batch_size)

    plan, report_md = build_retag_plan(
        root, proposals, rekordbox_xml.absolute() if rekordbox_xml else None
    )
    _print_plan(plan)
    out.write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
    report_out.write_text(report_md, encoding="utf-8")
    if save_spec:
        save_spec.write_text(
            json.dumps(
                [{"path": str(p.path), "fields": p.fields, "reason": p.reason,
                  "confidence": p.confidence} for p in proposals],
                indent=2,
            ),
            encoding="utf-8",
        )
        typer.echo(f"Saved proposals: {save_spec}  (replay with --spec)")
    typer.echo(f"\nDry run — nothing changed. Plan: {out}   Report: {report_out}")
    if plan.tag_edits:
        typer.echo(f"Review it, then:  librarian apply {out}")


@app.command()
def inbox(
    library_root: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Library root — the inbox must live inside it")],
    inbox_dir: Annotated[Optional[Path], typer.Option("--inbox", file_okay=False, help="Folder to drain (default: <library-root>/Inbox)")] = None,
    rekordbox_xml: Annotated[Optional[Path], typer.Option("--rekordbox-xml", exists=True, dir_okay=False, help="Collection XML: new tracks are ADDED to it + a playlist")] = None,
    playlist: Annotated[str, typer.Option("--playlist", help="Playlist node to create/append in the XML")] = "New This Week",
    organize: Annotated[bool, typer.Option("--organize/--no-organize", help="File new tracks into Genre/ folders")] = True,
    out: Annotated[Path, typer.Option("--out", help="Where to write the reviewable plan JSON")] = Path("plan.json"),
    report_out: Annotated[Path, typer.Option("--report", help="Where to write the inbox report")] = Path("inbox-report.md"),
) -> None:
    """Drain the Inbox: dedupe against the library, file new tracks, add them to
    rekordbox + a 'New This Week' playlist. Dry-run by default — NO changes."""
    root = library_root.absolute()
    inbox_path = (inbox_dir or (root / "Inbox")).absolute()
    if not inbox_path.is_dir():
        typer.echo(f"Inbox {inbox_path} does not exist — nothing to file.")
        raise typer.Exit(0)
    try:
        p, report = build_inbox_plan(
            root,
            inbox_path,
            organize_by_genre=organize,
            rekordbox_xml=rekordbox_xml.absolute() if rekordbox_xml else None,
            playlist_name=playlist,
        )
    except InboxError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)
    if not p.actions:
        typer.echo("Inbox empty — nothing to file.")
        report_out.write_text(report.render(), encoding="utf-8")
        raise typer.Exit(0)
    _print_plan(p)
    if p.rekordbox_additions and p.rekordbox_xml:
        typer.echo(f"\n+ {len(p.rekordbox_additions)} new tracks → rekordbox '{playlist}' playlist")
    elif p.rekordbox_additions:
        typer.echo(f"\n{len(p.rekordbox_additions)} new tracks filed (pass --rekordbox-xml to also add them to rekordbox)")
    out.write_text(json.dumps(p.to_dict(), indent=2), encoding="utf-8")
    report_out.write_text(report.render(), encoding="utf-8")
    typer.echo(f"\nDry run — nothing changed. Plan: {out}   Report: {report_out}")
    typer.echo(f"Review both, then:  librarian apply {out}")


def _plain_failure(exc: BaseException, look: str) -> str | None:
    """A drive that dropped out, or a database error, as a sentence that says what to do
    (``look`` is the command that settles and lists the runs). None for anything else."""
    if isinstance(exc, OSError):
        return (f"The drive that holds the library dropped out, or a file on it could not be reached "
                f"({exc}). Reconnect it, then run  {look}  : it settles any unfinished run before it "
                "lists them. Do not open Rekordbox meanwhile.")
    if any(c.__name__ == "DatabaseError" for c in type(exc).__mro__):
        return (f"Rekordbox's library, or a copy of it, could not be read ({exc}). Quit Rekordbox, wait "
                f"a minute, then run  {look}  to see where things stand.")
    return None


def _post_swap_line(library_root: Path) -> str:
    """W8's last step, as a named check rather than "check again"."""
    return ("Rekordbox started while the library was being updated. Quit Rekordbox without changing "
            f"anything, then run  librarian rekordbox-status --library {library_root}  : it checks "
            "that the changes are in the library.")


@app.command()
def apply(
    plan_file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="Reviewed plan JSON from `librarian plan`")],
    runs_dir: Annotated[Optional[Path], typer.Option("--runs-dir", help="Where undo journals + backups are kept (default: <library>/../.librarian-runs)")] = None,
    no_backup: Annotated[bool, typer.Option("--no-backup", help="Skip the pre-apply backup (only if you already have one)")] = False,
    full_backup: Annotated[bool, typer.Option("--full-backup", help="Back up the whole library, not just touched files")] = False,
    no_rekordbox: Annotated[bool, typer.Option("--no-rekordbox", help="Apply file moves even without a rekordbox XML in the plan (cues for moved tracks WILL break)")] = False,
) -> None:
    """Execute a reviewed plan, journaling every move so it can be undone."""
    p = Plan.from_dict(json.loads(plan_file.read_text(encoding="utf-8")))
    if not p.actions and not p.tag_edits and not p.rb_edits:
        typer.echo("Plan has nothing to apply.")
        raise typer.Exit(0)
    if p.rekordbox_db:
        # Rekordbox's own database follows every move (W14), so cues are safe; its runs
        # always live in the library's runs folder (W5).
        rd = db_runs_dir(p.library_root)
        if runs_dir is not None and runs_dir.absolute() != rd:
            typer.secho(f"A run that updates Rekordbox keeps its journal in {rd}; drop --runs-dir.",
                        fg="red", err=True)
            raise typer.Exit(1)
        undo_hint = f"librarian undo <run-id> --library {p.library_root}"
    else:
        _require_cue_safety(p, no_rekordbox)
        rd = _resolve_runs_dir(runs_dir, p.library_root)
        undo_hint = f"librarian undo <run-id> --runs-dir {rd}"
    notices: list = []
    try:
        try:
            journal = apply_plan(p, rd, backup=not no_backup, full_backup=full_backup, notices=notices)
        finally:
            for msg in notices:  # unfinished runs settled first (W10)
                typer.secho(msg, fg="yellow")
    except DbSwapError as exc:
        typer.secho(f"\nThe Rekordbox library update stopped at its last step: {exc}", fg="red", err=True)
        typer.secho("Do not press Undo yet and do not open Rekordbox. Run  librarian runs --library "
                    f"{p.library_root}  : it settles the run from the library's hashes first.",
                    fg="yellow", err=True)
        raise typer.Exit(1)
    except PartialApplyError as exc:
        typer.secho("\nApply FAILED partway — the library is partially changed, NOT unchanged.",
                    fg="red", err=True)
        typer.secho(f"Cause: {exc.__cause__ or exc}", fg="red", err=True)
        if isinstance(exc.__cause__, OSError):  # the drive went away mid-run: say what to do first
            look = (f"librarian runs --library {p.library_root}" if p.rekordbox_db
                    else f"librarian runs --runs-dir {rd}")
            typer.secho(_plain_failure(exc.__cause__, look), fg="red", err=True)
        if exc.journal.rekordbox_db is not None and "Rekordbox library was not changed" not in str(exc):
            typer.secho("Your Rekordbox library was not changed. Press Undo to put the moved files "
                        "back, and do not use Relocate in Rekordbox meanwhile.", fg="yellow", err=True)
        typer.secho(f"Run {exc.run_id} is recorded and undoable:\n"
                    f"  {undo_hint.replace('<run-id>', exc.run_id)}", fg="yellow", err=True)
        raise typer.Exit(1)
    except EngineError as exc:
        typer.secho(f"Refused to apply (nothing changed): {exc}", fg="red", err=True)
        raise typer.Exit(1)
    except Exception as exc:
        look = (f"librarian runs --library {p.library_root}" if p.rekordbox_db
                else f"librarian runs --runs-dir {rd}")
        said = _plain_failure(exc, look)
        if said is None:
            raise
        typer.secho(said, fg="red", err=True)
        raise typer.Exit(1)
    done = sum(1 for a in journal.actions if a.status == DONE)
    retagged = sum(1 for t in journal.tag_edits if t.status == DONE)
    failed = sum(1 for t in journal.tag_edits if t.status != DONE)
    bits = []
    if done or not retagged:  # always name actions unless this was a tag-only run
        bits.append(f"{done} action{'s' if done != 1 else ''}")
    if retagged:
        bits.append(f"{retagged} tag repair{'s' if retagged != 1 else ''}")
    typer.secho(f"\nApplied {', '.join(bits)}.", fg="green")
    if failed:
        typer.secho(
            f"{failed} tag repair(s) could not be written (unsupported file?) — left unchanged.",
            fg="yellow",
        )
    if journal.backup:
        typer.echo(f"Backup ({journal.backup['mode']}): {journal.backup['files']} files in {journal.backup['dir']}")
    if journal.rekordbox and journal.rekordbox.get("rewritten"):
        typer.echo(f"rekordbox XML updated: {journal.rekordbox['original']}")
    if journal.rekordbox_db is not None:
        n = len(journal.rekordbox_db.get("edits", []))
        typer.echo(f"Rekordbox library updated ({n} edit{'s' if n != 1 else ''}); "
                   f"its backup: {journal.rekordbox_db.get('backup')}")
        if journal.rekordbox_db.get("post_swap"):
            typer.secho(_post_swap_line(p.library_root), fg="yellow")
    typer.echo(f"Run id: {journal.run_id}")
    typer.echo(f"Undo with:  {undo_hint.replace('<run-id>', journal.run_id)}")


@app.command()
def undo(
    run_id: Annotated[str, typer.Argument(help="Run id from a previous apply")],
    runs_dir: Annotated[Optional[Path], typer.Option("--runs-dir", help="Where undo journals are kept (default: ~/DJ/.librarian-runs or $LIBRARIAN_RUNS_DIR)")] = None,
    library: Annotated[Optional[Path], typer.Option("--library", help="Library root of a run that updated Rekordbox: its runs live in <library>/../.librarian-runs")] = None,
) -> None:
    """Reverse a run — files, rekordbox XML, and Rekordbox's library (newest run first)."""
    rd = db_runs_dir(library) if library is not None else _resolve_runs_dir(runs_dir, None)
    notices: list = []
    try:
        try:
            journal = undo_run(run_id, rd, notices=notices)
        finally:
            for msg in notices:  # unfinished runs settled first (W10)
                typer.secho(msg, fg="yellow")
    except DbSwapError as exc:
        typer.secho(f"The undo stopped at its last step: {exc}", fg="red", err=True)
        raise typer.Exit(1)
    except EngineError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)
    except Exception as exc:
        look = f"librarian runs --library {library}" if library is not None else f"librarian runs --runs-dir {rd}"
        said = _plain_failure(exc, look)
        if said is None:
            raise
        typer.secho(said, fg="red", err=True)
        raise typer.Exit(1)
    reverted = sum(1 for a in journal.actions if a.status == "reverted")
    retags = sum(1 for t in journal.tag_edits if t.status == "reverted")
    bits = []
    if reverted or not retags:
        bits.append(f"{reverted} action{'s' if reverted != 1 else ''}")
    if retags:
        bits.append(f"{retags} tag repair{'s' if retags != 1 else ''}")
    typer.secho(f"Undid run {run_id}: reversed {', '.join(bits)}.", fg="green")
    undos = (journal.rekordbox_db or {}).get("undos") or []
    report = (undos[-1].get("undo_plan") or {}) if undos else {}
    kept = list(dict.fromkeys(list((journal.rekordbox_db or {}).get("files_left_alone") or [])
                              + list(journal.undo_notes) + list(report.get("left_alone") or [])))
    if kept:  # each sentence says itself what was left as it is, once (never "left alone: ... left alone")
        typer.secho("Left as it is:", fg="yellow")
        for line in kept:
            typer.secho(f"  - {line}", fg="yellow")
    if undos:
        for line in report.get("notes", []):
            typer.echo(f"  {line}")
        for w in undos[-1].get("warnings") or []:
            if undos[-1].get("post_swap"):
                w = _post_swap_line(journal.library_root)
            typer.secho(w, fg="yellow")


@app.command()
def runs(
    runs_dir: Annotated[Optional[Path], typer.Option("--runs-dir", help="Where undo journals are kept (default: ~/DJ/.librarian-runs or $LIBRARIAN_RUNS_DIR)")] = None,
    library: Annotated[Optional[Path], typer.Option("--library", help="Library root of runs that updated Rekordbox: they live in <library>/../.librarian-runs, and unfinished ones are settled first")] = None,
) -> None:
    """List apply runs and their status."""
    rd = db_runs_dir(library) if library is not None else _resolve_runs_dir(runs_dir, None)
    look = f"librarian runs --library {library}" if library is not None else f"librarian runs --runs-dir {rd}"
    try:
        _list_runs(rd, library)
    except Exception as exc:
        said = _plain_failure(exc, look)
        if said is None:
            raise
        typer.secho(said, fg="red", err=True)
        raise typer.Exit(1)


def _list_runs(rd: Path, library: Optional[Path]) -> None:
    if library is not None:
        from . import rb_run

        if not rd.parent.is_dir():
            typer.secho(f"The drive that holds the library ({rd.parent}) is not connected. Connect it "
                        "and try again.", fg="red", err=True)
            raise typer.Exit(1)
        try:
            for msg in rb_run.settle_unfinished(rd):  # W10, before they are shown
                typer.secho(msg, fg="yellow")
        except EngineError as exc:
            typer.secho(str(exc), fg="red", err=True)
    broken: list = []
    journals = list_runs(rd, broken=broken)
    for b in broken:
        typer.secho(f"✗ broken run  {b.path}: {b.message}", fg="red")
    if not journals:
        if not broken:  # (a broken run is a run: never "no runs" beside it)
            typer.echo(f"No runs recorded under {rd}.")
        return
    busy = None
    for j in journals:
        n = len(j.actions)
        marker = "✓" if j.status == APPLIED else ("↺" if j.status == "undone" else "…")
        db = ""
        if j.rekordbox_db is not None:
            last_undo = (j.rekordbox_db.get("undos") or [{}])[-1]
            unsettled = j.rekordbox_db.get("outcome") is None or (
                j.rekordbox_db.get("undos") and last_undo.get("outcome") is None)
            if unsettled and busy is None:
                from . import rb_run

                busy = rb_run.running_now()  # another command holds the library's lock
            if unsettled and busy:
                db = "  rekordbox: running now"
            else:
                db = f"  rekordbox: {j.rekordbox_db.get('outcome') or 'unsettled'}"
                last = last_undo.get("outcome")
                db += f", undo {last}" if last else ""
        typer.echo(f"{marker} {j.run_id}  {j.status:8}  {n} actions  {j.library_root}{db}")


def _describe_edit(r: dict) -> str:
    t = r["type"]
    if t == "relink":
        n = len(r["rows"])
        return (f"relink {n} track row{'s' if n != 1 else ''}: {r['old_path']} -> {r['new_path']}"
                if n else f"(not in Rekordbox) {r['old_path']}")
    if t == "genre":
        return f"genre of track {r['track_id']} -> {r['genre']!r}" + (" (new genre)" if r["genre_created"] else "")
    if t == "playlist_create":
        return f"playlist {r['name']!r}: " + ("create" if r["created"] else "exists already")
    if t == "playlist_add":
        return (f"add track {r['track_id']} to playlist {r['playlist_id']}"
                + (" (already in it)" if r["skipped"] else f" at the end (no. {r['track_no']})"))
    if t == "track_add":
        return f"add a track row for {r['path']} (title {r['title']!r})"
    if t == "repoint":
        return (f"playlist {r['playlist_id']}, place {r['track_no']}: track {r['dropped_id']} -> track "
                f"{r['keeper_id']}" + (" (it is there already: the place is taken out, the tracks after it move "
                                       "up one)" if r["mode"] == "removed" else ""))
    if t == "merge_stats":
        return (f"add the plays of track{'s' if len(r['dropped_ids']) != 1 else ''} {', '.join(r['dropped_ids'])} "
                f"({r['plays_added']}) to track {r['keeper_id']}; its rating {r['old_rating']} -> {r['merged_rating']}")
    if t == "mytag_move":
        return f"My Tag {r['tag_id']}: from track {r['dropped_id']} to track {r['keeper_id']}"
    if t == "history_move":
        return f"history entry (list {r['history_id']}): from track {r['dropped_id']} to track {r['keeper_id']}"
    if t == "take_library_copy":
        spare = ", ".join(r["spare_ids"])
        return (f"track {r['moved_id']} (at {r['old_path']}) moves onto your library copy {r['library_copy']}"
                + (f"; its old entry {spare} follows the cleared file to {r['new_path']}" if spare else "")
                + ("; it takes the library copy's genre" if r["old_genre_id"] != r["new_genre_id"] else ""))
    return t


@app.command("rekordbox-status")
def rekordbox_status(
    library: Annotated[Optional[Path], typer.Option("--library", help="Library root, to check space on the drive that keeps its runs")] = None,
) -> None:
    """Say, in plain words, whether the librarian may update Rekordbox's library right now."""
    from . import rb_run

    ok, lines = rb_run.guard_status(None, library=library.absolute() if library else None)
    for line in lines:
        typer.secho(line, fg="green" if ok else "red")
    raise typer.Exit(0 if ok else 1)


@app.command("rekordbox-edits")
def rekordbox_edits(
    plan_file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="Reviewed plan JSON")],
) -> None:
    """Print the edits a plan would make to Rekordbox's library. Nothing is committed:
    the edits are worked out on a private copy and rolled back."""
    from . import rb_run
    from .rb_db import RbError

    p = Plan.from_dict(json.loads(plan_file.read_text(encoding="utf-8")))
    if not p.rekordbox_db:
        typer.echo("This plan does not update Rekordbox's library; if it did, it would make:")
    try:
        records = rb_run.preview(p)
    except (EngineError, RbError) as exc:
        typer.secho(f"The plan's Rekordbox edits cannot be made: {exc}", fg="red", err=True)
        raise typer.Exit(1)
    if not records:
        typer.echo("No Rekordbox edits.")
    for i, r in enumerate(records, 1):
        typer.echo(f"{i:>3} {_describe_edit(r)}")


SERVE_CLOSED = ("librarian serve has been replaced by the Librarian app. Use the Dock icon, or run: "
                "librarian app")


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def serve(ctx: typer.Context) -> None:
    """Closed: replaced by the Librarian app (librarian app). Starts nothing."""
    # G15a: its pages read USB sticks and offered the old rules. Whatever it is given, it
    # says so in one sentence and starts nothing.
    typer.secho(SERVE_CLOSED, fg="red", err=True)
    raise typer.Exit(1)


@app.command("app")
def app_cmd(
    port: Annotated[Optional[int], typer.Option("--port", help="Port to use (default: the one in your settings, 8791)")] = None,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="Do not open the browser")] = False,
    home: Annotated[Optional[Path], typer.Option("--home", hidden=True, help="Home folder for the settings (tests)")] = None,
    idle_minutes: Annotated[float, typer.Option("--idle-minutes", hidden=True, help="Stop after this many idle minutes")] = 120.0,
    rekordbox_db: Annotated[Optional[Path], typer.Option("--rekordbox-db", hidden=True, help="A test Rekordbox database (tests and driven runs)")] = None,
    background: Annotated[bool, typer.Option("--background", help="Start it as its own process (log: ~/Library/Logs/Librarian/app.log), open the tab and return (the Dock icon uses this)")] = False,
) -> None:
    """Open the librarian window: start it (unless it is already running) and open Home in the browser."""
    try:
        from .window import launcher
        from .window.launcher import AppError
    except ModuleNotFoundError:
        typer.secho("web extra not installed — run:  pip install -e '.[web]'", fg="red", err=True)
        raise typer.Exit(1)
    the_home = (home or Path.home()).absolute()
    try:
        if background:
            child_args: list[str] = []
            if idle_minutes != 120.0:
                child_args += ["--idle-minutes", str(idle_minutes)]
            if rekordbox_db:
                child_args += ["--rekordbox-db", str(rekordbox_db.absolute())]
            launcher.run_app_background(the_home, port=port, open_browser=not no_browser,
                                        child_args=child_args)
            return
        launcher.run_app(the_home, port=port, open_browser=not no_browser,
                         idle_seconds=idle_minutes * 60, check_every=min(30.0, max(1.0, idle_minutes * 60 / 4)),
                         rb_live=rekordbox_db.absolute() if rekordbox_db else None)
    except AppError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)


@app.command("app-bundle")
def app_bundle(
    folder: Annotated[Path, typer.Argument(help="Folder to write Librarian.app into")],
) -> None:
    """Write a minimal Librarian.app (double-click opens the window) into FOLDER, and say
    which folder's code the icon will run and that folder's commit."""
    from .window import launcher

    command = launcher.launcher_command()
    try:
        bundle = launcher.write_app_bundle(folder, command=command)
    except launcher.AppError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1)
    typer.echo(f"Wrote {bundle}. Drag it to the Dock; a double-click opens Librarian.")
    code, commit = launcher.code_folder(command)
    if code is None:
        typer.echo("Could not tell which folder's code the icon will run: start the icon once and read "
                   "~/Library/Logs/Librarian/app.log.")
        return
    typer.echo(f"The icon runs the code in {code}")
    if not commit:
        typer.echo("That folder is not in a git checkout, so it has no commit to show.")
        return
    dirty = launcher.uncommitted(code)  # the lead's reading at the install is exact (after the recheck)
    state = "" if dirty is False else f" {launcher.UNCOMMITTED if dirty else launcher.UNCOMMITTED_UNKNOWN}"
    typer.echo(f"That folder's commit: {commit}{state}")


if __name__ == "__main__":
    app()
