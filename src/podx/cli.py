"""The podx command line."""

from __future__ import annotations

import argparse
import sys

from . import EXIT_OK, EXIT_USAGE, PodxError, __version__
from . import actions
from . import config
from . import library as lib
from . import events, llm, paths, render, watch


def _eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


# --------------------------------------------------------------------------
# export / translate / summarize - the logic lives in actions.py; this layer
# only handles arguments and output.
# --------------------------------------------------------------------------

def do_export(args) -> int:
    result = actions.run_export(
        args.target,
        title=args.title,
        out_dir=args.out,
        fmt=args.format,
        timestamps=not args.no_timestamps,
        speakers=not args.no_speakers,
        wait=args.wait,
        log=_eprint,
    )
    print(result.path)
    return EXIT_OK


def do_translate(args) -> int:
    result = actions.run_translate(
        args.target,
        title=getattr(args, "title", None),
        out_dir=args.out,
        to=args.to,
        model=args.model,
        wait=getattr(args, "wait", watch.DEFAULT_WAIT),
        max_chunks=args.max_chunks,
        log=_eprint,
    )
    print(result.path)
    return EXIT_OK


def do_summarize(args) -> int:
    result = actions.run_summarize(
        args.target,
        title=getattr(args, "title", None),
        out_dir=args.out,
        lang=args.lang,
        style=args.style,
        model=args.model,
        wait=getattr(args, "wait", watch.DEFAULT_WAIT),
        log=_eprint,
    )
    print(result.path)
    return EXIT_OK


# --------------------------------------------------------------------------
# run - export, then optionally summarize and translate, in one go.
# This is what the Podx app drives, with --json.
# --------------------------------------------------------------------------

def do_run(args) -> int:
    out = events.Emitter(enabled=args.json)
    log = out.log if args.json else _eprint
    try:
        actions.run_pipeline(
            args.target,
            summarize=args.summarize,
            translate=args.translate,
            summary_lang=args.summary_lang,
            summary_style=args.summary_style,
            summary_model=args.summary_model,
            translate_to=args.translate_to,
            translate_model=args.translate_model,
            wait=args.wait,
            log=log,
            on_episode=out.episode if args.json else None,
            on_output=out.output if args.json else (lambda _k, path: print(path)),
            on_tick=out.waiting if args.json else None,
        )
    except PodxError as exc:
        if args.json:
            out.error(exc.message, exc.code)
            return exc.code
        raise
    out.done()
    return EXIT_OK


# --------------------------------------------------------------------------
# list / info
# --------------------------------------------------------------------------

def do_list(args) -> int:
    # Scan the cache directory once; a six-level glob per episode is far too slow.
    cached_ids = lib.cached_track_ids()
    with lib.open_db() as conn:
        if args.cached:
            episodes = lib.episodes_by_track_ids(
                conn, cached_ids, limit=args.limit, search=args.search
            )
        else:
            episodes = lib.list_episodes(conn, limit=args.limit, search=args.search)

    if getattr(args, "json", False):
        import json as _json

        print(
            _json.dumps(
                [
                    {
                        "track_id": ep.track_id,
                        "title": ep.title,
                        "show": ep.show_title,
                        "date": ep.pub_date.strftime("%Y-%m-%d") if ep.pub_date else "",
                        "cached": ep.track_id in cached_ids,
                    }
                    for ep in episodes
                ],
                ensure_ascii=False,
            )
        )
        return EXIT_OK

    rows = []
    for ep in episodes:
        cached = ep.track_id in cached_ids
        date = ep.pub_date.strftime("%Y-%m-%d") if ep.pub_date else "----------"
        rows.append((str(ep.track_id), date, ep.show_title, ep.title, "yes" if cached else "no"))

    if not rows:
        _eprint("No episodes matched. Try another keyword, or drop --cached.")
        return EXIT_OK

    # Pad by display width (full-width characters count as 2) or the header drifts.
    pad = lib.pad_display
    show_w = min(max((lib.east_asian_width(r[2]) for r in rows), default=5), 28)
    print(
        f"{pad('trackId', 14)} {pad('Date', 10)} {pad('Show', show_w)} "
        f"{pad('cached', 6)} Title"
    )
    for track_id, date, show, title, cached in rows:
        print(
            f"{pad(track_id, 14)} {pad(date, 10)} {pad(show, show_w)} "
            f"{pad(cached, 6)} {title}"
        )
    return EXIT_OK


def do_info(args) -> int:
    with lib.open_db() as conn:
        episode = lib.resolve_episode(conn, args.target, getattr(args, "title", None))

    published = episode.pub_date.strftime("%Y-%m-%d") if episode.pub_date else "-"
    played = episode.last_played.strftime("%Y-%m-%d %H:%M") if episode.last_played else "-"
    print(f"Title:      {episode.title}")
    print(f"Show:       {episode.show_title}")
    print(f"Author:     {episode.author or episode.show_author or '-'}")
    print(f"trackId:    {episode.track_id}")
    print(f"collection: {episode.collection_id or '-'}")
    print(f"Published:  {published}")
    print(f"Duration:   {lib.format_duration(episode.duration) or '-'}")
    print(f"LastPlayed: {played}")
    print(f"Link:       {episode.url or '-'}")
    print("TTML candidates:")
    candidates = episode.candidate_ttml_paths()
    if not candidates:
        print("  (no transcript identifier in the database)")
    for path in candidates:
        print(f"  [{'present' if path.is_file() else 'missing'}] {path}")
    found = episode.find_ttml()
    if found is not None and found not in candidates:
        print(f"  [present] {found}   <- found by glob")
    print(
        "Cached:     "
        + ("yes" if found is not None else "no (open the Transcript panel in Podcasts first)")
    )
    if episode.description:
        desc = episode.description.strip().replace("\n", " ")
        print(f"Description: {desc[:300]}{'...' if len(desc) > 300 else ''}")
    return EXIT_OK


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------

def _print_settings() -> None:
    active = llm.active_provider()
    chosen = config.stored_provider()
    print(f"Config file:   {config.config_path()}")
    print(f"Output folder: {paths.default_output_root()}")
    print(f"Summary language: {llm.language_name(config.summary_lang())} ({config.summary_lang()})")
    suffix = "" if chosen else "  [auto-detected; no provider chosen yet]"
    print(f"Provider:      {active}  ({config.PROVIDER_LABELS[active]}){suffix}")
    print("")
    print("Providers:")
    for name in config.PROVIDERS:
        marker = "*" if name == active else " "
        if name == config.PROVIDER_CLAUDE_CLI:
            binary = llm.find_claude_binary()
            state = f"claude at {binary}" if binary else "not installed"
        else:
            source = config.api_key_source(name)
            key = config.api_key(name)
            state = (
                f"key {config.mask(key)} (from {source})" if source else "no key set"
            )
        model = config.model_override(name)
        if model:
            state += f", model pinned to {model}"
        print(f" {marker} {name:<11} {state}")

    if not llm.ready_providers():
        print("")
        print("No AI provider is set up yet, so translate and summarize will not run.")
        print("Exporting transcripts works without one.")
        print("")
        print("To enable them, either install the Claude Code CLI and sign in:")
        print("    https://claude.com/claude-code")
        print("or paste an API key for one of:")
        for name in config.KEYED_PROVIDERS:
            url = config.KEY_CONSOLE_URLS.get(name, "")
            print(f"    podx settings --provider {name:<9} --api-key -    # {url}")


def _read_api_key(value: str) -> str:
    """`--api-key -` reads the key from stdin, so it stays out of shell history."""
    if value == "-":
        return sys.stdin.readline().strip()
    return value.strip()


def _settings_json() -> dict:
    """The same provider picture the app's Settings panel shows."""
    return {
        "provider": llm.active_provider(),
        "chosen": bool(config.stored_provider()),
        "ready": bool(llm.ready_providers()),
        "ready_providers": llm.ready_providers(),
        "config_path": str(config.config_path()),
        "output_root": str(paths.default_output_root()),
        "summary_lang": config.summary_lang(),
        "providers": [
            {
                "id": name,
                "label": config.PROVIDER_LABELS[name],
                "needs_key": name in config.KEYED_PROVIDERS,
                "ready": llm.provider_ready(name),
                "model": config.model_override(name),
                "default_model": llm.PROVIDER_TIER_MODELS.get(name, {}).get(llm.DEFAULT_SUMMARIZE_MODEL, ""),
                "has_key": bool(config.api_key(name)) if name in config.KEYED_PROVIDERS else False,
                "key_masked": (
                    config.mask(config.api_key(name))
                    if name in config.KEYED_PROVIDERS
                    else ""
                ),
                "key_source": config.api_key_source(name),
                "key_url": config.KEY_CONSOLE_URLS.get(name, ""),
                "env_vars": list(config.ENV_KEYS.get(name, ())),
                "cli_path": (
                    llm.find_claude_binary() if name == config.PROVIDER_CLAUDE_CLI else None
                ),
                "install_url": (
                    "https://claude.com/claude-code"
                    if name == config.PROVIDER_CLAUDE_CLI
                    else ""
                ),
            }
            for name in config.PROVIDERS
        ],
    }


def do_settings(args) -> int:
    changed = False
    # --provider both switches the active provider and scopes the other flags.
    target = args.provider or llm.active_provider()

    if args.provider:
        config.set_provider(args.provider)
        changed = True
        print(f"Provider set to {args.provider} ({config.PROVIDER_LABELS[args.provider]}).")

    if args.clear_api_key:
        try:
            config.clear_api_key(target)
        except ValueError as exc:
            _eprint(str(exc))
            return EXIT_USAGE
        changed = True
        print(f"Removed the stored {target} API key.")
    elif args.api_key:
        key = _read_api_key(args.api_key)
        if not key:
            _eprint("No key was given.")
            return EXIT_USAGE
        try:
            config.set_api_key(key, target)
        except ValueError as exc:
            _eprint(str(exc))
            return EXIT_USAGE
        changed = True
        print(f"Saved the {target} API key to {config.config_path()} (mode 0600).")

    if args.model is not None:
        config.set_model(args.model, target)
        changed = True
        if args.model:
            print(f"Pinned {target} to model {args.model}.")
        else:
            print(f"Cleared the model override for {target}.")

    if args.output_root is not None:
        config.set_output_root(args.output_root)
        changed = True
        print(f"Output folder set to {paths.default_output_root()}.")

    if args.summary_lang is not None:
        try:
            config.set_summary_lang(args.summary_lang)
        except ValueError as exc:
            _eprint(str(exc))
            return EXIT_USAGE
        changed = True
        print(f"Summaries will be written in {llm.language_name(config.summary_lang())}.")

    if getattr(args, "json", False):
        import json as _json

        print(_json.dumps(_settings_json(), ensure_ascii=False))
        return EXIT_OK

    if args.show or not (changed or args.test):
        _print_settings()

    if args.test:
        active = llm.active_provider()
        print(f"Testing the {active} provider...", flush=True)
        try:
            reply = llm.test_connection()
        except PodxError as exc:
            _eprint(f"Test failed: {exc.message}")
            return exc.code
        print(f"Test succeeded. The model replied: {reply.strip()[:80]}")
    return EXIT_OK


# --------------------------------------------------------------------------
# serve
# --------------------------------------------------------------------------

def do_serve(args) -> int:
    from . import server

    return server.serve(port=args.port, open_page=not args.no_open, log=_eprint)


# --------------------------------------------------------------------------
# argparse
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="podx",
        description=(
            "Export transcripts that the Apple Podcasts app has already generated, "
            "then translate or summarise them with the AI provider of your choice."
        ),
    )
    parser.add_argument("--version", action="version", version=f"podx {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # export
    p_export = sub.add_parser("export", help="export a transcript")
    p_export.add_argument("target", nargs="?", help="an Apple Podcasts link or a trackId")
    p_export.add_argument("--title", help="search by title keyword instead of a link/trackId")
    p_export.add_argument("--out", help="output directory")
    p_export.add_argument("--format", choices=render.FORMATS, default="md")
    p_export.add_argument("--no-timestamps", action="store_true", help="omit timestamps")
    p_export.add_argument("--no-speakers", action="store_true", help="omit speaker labels")
    p_export.add_argument(
        "--wait",
        type=int,
        default=watch.DEFAULT_WAIT,
        help="seconds to wait for an uncached transcript (0 = do not wait)",
    )
    p_export.set_defaults(func=do_export)

    # translate
    p_tr = sub.add_parser("translate", help="translate a transcript")
    p_tr.add_argument("target", nargs="?", help="a link, a trackId, or a path to transcript.md")
    p_tr.add_argument("--title", help="search by title keyword")
    p_tr.add_argument("--to", default="en", help="target language (default: en)")
    p_tr.add_argument(
        "--model",
        default=llm.DEFAULT_TRANSLATE_MODEL,
        help=(
            "fast, balanced or powerful, or a model id your provider knows "
            f"(default: {llm.DEFAULT_TRANSLATE_MODEL})"
        ),
    )
    p_tr.add_argument("--out", help="output directory")
    p_tr.add_argument("--wait", type=int, default=watch.DEFAULT_WAIT)
    p_tr.add_argument(
        "--max-chunks", type=int, default=0, help="translate only the first N chunks (debugging)"
    )
    p_tr.set_defaults(func=do_translate)

    # summarize
    p_sum = sub.add_parser("summarize", help="summarise a transcript")
    p_sum.add_argument("target", nargs="?", help="a link, a trackId, or a path to transcript.md")
    p_sum.add_argument("--title", help="search by title keyword")
    p_sum.add_argument("--lang", default=None, help="output language (default: the one saved with `podx settings --summary-lang`, en unless changed)")
    p_sum.add_argument("--style", choices=("brief", "detailed"), default="detailed")
    p_sum.add_argument(
        "--model",
        default=llm.DEFAULT_SUMMARIZE_MODEL,
        help=(
            "fast, balanced or powerful, or a model id your provider knows "
            f"(default: {llm.DEFAULT_SUMMARIZE_MODEL})"
        ),
    )
    p_sum.add_argument("--out", help="output directory")
    p_sum.add_argument("--wait", type=int, default=watch.DEFAULT_WAIT)
    p_sum.set_defaults(func=do_summarize)

    # run
    p_run = sub.add_parser(
        "run", help="export, then optionally summarize and translate, in one go"
    )
    p_run.add_argument("target", nargs="?", help="an Apple Podcasts link or a trackId")
    p_run.add_argument("--summarize", action="store_true", help="also summarize")
    p_run.add_argument("--translate", action="store_true", help="also translate")
    p_run.add_argument("--summary-lang", default=None, help="summary language (default: the saved setting)")
    p_run.add_argument("--summary-style", choices=("brief", "detailed"), default="detailed")
    p_run.add_argument("--summary-model", default=llm.DEFAULT_SUMMARIZE_MODEL)
    p_run.add_argument("--translate-to", default="en")
    p_run.add_argument("--translate-model", default=llm.DEFAULT_TRANSLATE_MODEL)
    p_run.add_argument("--wait", type=int, default=watch.DEFAULT_WAIT)
    p_run.add_argument(
        "--json",
        action="store_true",
        help="emit newline-delimited JSON progress events, for scripting",
    )
    p_run.set_defaults(func=do_run)

    # list
    p_list = sub.add_parser("list", help="list episodes in your library")
    p_list.add_argument("--cached", action="store_true", help="only those with a local transcript")
    p_list.add_argument("--limit", type=int, default=50)
    p_list.add_argument("--search", help="filter by title or show name")
    p_list.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    p_list.set_defaults(func=do_list)

    # settings
    p_set = sub.add_parser("settings", help="choose an AI provider and manage API keys")
    p_set.add_argument(
        "--provider",
        choices=config.PROVIDERS,
        help="switch provider; also scopes --api-key and --model to that provider",
    )
    p_set.add_argument(
        "--api-key",
        metavar="KEY",
        help="save an API key for the provider ('-' reads it from stdin)",
    )
    p_set.add_argument("--clear-api-key", action="store_true", help="delete the stored API key")
    p_set.add_argument(
        "--model", metavar="ID", help="pin a model id for the provider (empty string clears it)"
    )
    p_set.add_argument("--output-root", metavar="DIR", help="where transcripts are written")
    p_set.add_argument(
        "--summary-lang", metavar="CODE", help="language summaries are written in, e.g. en or zh"
    )
    p_set.add_argument("--show", action="store_true", help="print the current settings")
    p_set.add_argument("--test", action="store_true", help="send one test request")
    p_set.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    p_set.set_defaults(func=do_settings)

    # serve
    from .server import DEFAULT_PORT

    p_serve = sub.add_parser("serve", help="start the local web interface")
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_serve.add_argument("--no-open", action="store_true", help="do not open a browser")
    p_serve.set_defaults(func=do_serve)

    # info
    p_info = sub.add_parser("info", help="show episode metadata and TTML paths")
    p_info.add_argument("target", nargs="?", help="a link or a trackId")
    p_info.add_argument("--title", help="search by title keyword")
    p_info.set_defaults(func=do_info)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in ("export", "translate", "summarize", "info", "run"):
        if not args.target and not getattr(args, "title", None):
            _eprint("Give an Apple Podcasts link, a trackId, or search with --title.")
            return EXIT_USAGE
    try:
        return args.func(args)
    except PodxError as exc:
        _eprint(exc.message)
        return exc.code
    except KeyboardInterrupt:
        _eprint("Interrupted.")
        return EXIT_USAGE
    except BrokenPipeError:
        return EXIT_OK
