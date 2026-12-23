"""``jarvis serve`` — OpenAI-compatible API server."""

from __future__ import annotations

import logging
import os
import sys

import click
from rich.console import Console

from openjarvis.cli._banner import print_banner
from openjarvis.core.config import load_config
from openjarvis.core.credentials import inject_credentials
from openjarvis.core.events import EventBus
from openjarvis.core.paths import get_config_dir
from openjarvis.engine import (
    discover_engines,
    discover_models,
    get_engine,
)
from openjarvis.intelligence import (
    merge_discovered_models,
    register_builtin_models,
)

logger = logging.getLogger(__name__)

_DEFAULT_TOOLS = frozenset({"think", "calculator", "web_search"})


def _resolve_server_cors_origins(configured: object) -> list[str]:
    """Resolve server CORS origins with environment taking precedence."""
    raw = os.environ.get("OPENJARVIS_CORS_ORIGINS", "").strip()
    if raw:
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    if isinstance(configured, list):
        return [origin for origin in configured if isinstance(origin, str)]
    return []


def _resolve_allowed_tools(config: object) -> tuple[set[str], bool]:
    """Return configured tool names and whether the selection was explicit.

    ``tools.enabled`` is the canonical setting used by ``SystemBuilder`` and
    the interactive CLI.  ``agent.tools`` remains as a backward-compatible
    fallback, followed by the server's default tool set when neither is set.
    """
    configured = config.tools.enabled or config.agent.tools
    if not configured:
        return set(_DEFAULT_TOOLS), False

    if isinstance(configured, list):
        allowed = {
            tool.strip()
            for tool in configured
            if isinstance(tool, str) and tool.strip()
        }
    else:
        allowed = {tool.strip() for tool in configured.split(",") if tool.strip()}
    return allowed, True


_COORDINATION_STORE: list = []


def _coordination_store() -> object:
    """Process-wide coordination store (leases, delivery records), or None."""
    if not _COORDINATION_STORE:
        try:
            from openjarvis.coordination import open_store
            from openjarvis.core.config import get_config_dir

            _COORDINATION_STORE.append(open_store(get_config_dir()))
        except Exception as exc:
            logger.warning("Coordination store unavailable: %s", type(exc).__name__)
            _COORDINATION_STORE.append(None)
    return _COORDINATION_STORE[0]


def _mount_shortcut(app, system, tasks, agent_name) -> None:  # noqa: ANN001
    """Mount POST /shortcut/ask when OPENJARVIS_SHORTCUT_TOKEN_HASHES is set."""
    try:
        from openjarvis.server.shortcut_routes import (
            ShortcutService,
            create_shortcut_router,
        )

        def _ask(text: str, system_prompt: str) -> str:
            kwargs = {"context": False, "system_prompt": system_prompt}
            if agent_name and agent_name != "none":
                kwargs["agent"] = agent_name
            return system.ask(text, **kwargs).get("content", "")

        service = ShortcutService.from_env(
            tasks=tasks,
            ask=_ask if system is not None else None,
            coordination=_coordination_store(),
        )
        if service.enabled:
            app.include_router(create_shortcut_router(service))
            logger.info("Shortcut voice endpoint enabled")
    except Exception as exc:
        logger.warning("Shortcut endpoint unavailable: %s", type(exc).__name__)


def _enable_telegram_voice(channel_bridge: object) -> None:
    """Turn on German voice notes for Telegram when OPENJARVIS_VOICE=1."""
    try:
        from openjarvis.channels.telegram import TelegramChannel
        from openjarvis.channels.telegram_voice import TelegramVoice
        from openjarvis.core.config import get_config_dir

        if not isinstance(channel_bridge, TelegramChannel):
            return
        voice = TelegramVoice.from_env(get_config_dir())
        if voice is not None:
            channel_bridge.set_voice(voice)
            logger.info("Telegram voice notes enabled")
    except Exception as exc:
        logger.warning("Telegram voice unavailable: %s", type(exc).__name__)


def _start_telegram_tasks(
    config: object, channel_bridge: object, system: object, agent_name: str
) -> object:
    """Start one-off Telegram tasks (/aufgabe, /aufgaben, /abbrechen).

    Only for the Telegram channel. Tasks are stored in
    ``<config dir>/telegram_tasks.db`` and run through the same chat agent as
    normal messages, without extra tools. Returns the service or ``None``.
    """
    try:
        from openjarvis.channels.telegram import TelegramChannel
        from openjarvis.channels.telegram_tasks import TelegramTaskService
        from openjarvis.core.config import get_config_dir

        if not isinstance(channel_bridge, TelegramChannel):
            return None

        def _run_prompt(text: str) -> str:
            kwargs = {"context": False}
            if agent_name and agent_name != "none":
                kwargs["agent"] = agent_name
            return system.ask(text, **kwargs).get("content", "")

        from openjarvis.coordination import LeaseGuard

        store = _coordination_store()
        service = TelegramTaskService(
            channel_bridge,
            get_config_dir() / "telegram_tasks.db",
            run_prompt=_run_prompt,
            coordination=store,
            lease=LeaseGuard(store, "telegram-tasks") if store is not None else None,
        )
        service.start()
        return service
    except Exception as exc:
        logger.warning("Telegram tasks unavailable: %s", type(exc).__name__)
        return None


def _inject_serve_tool_deps(
    tools: list,
    *,
    engine: object,
    model_name: str,
    memory_backend: object = None,
    channel_backend: object = None,
) -> None:
    """Inject runtime dependencies into resolved ``jarvis serve`` tools."""
    if not tools:
        return
    from openjarvis.system.builder import SystemBuilder

    for tool in tools:
        SystemBuilder._inject_tool_deps(
            tool,
            engine,
            model_name,
            memory_backend,
            channel_backend,
        )


def _build_serve_tools(
    config: object,
    *,
    engine: object,
    model_name: str,
    memory_backend: object = None,
    channel_backend: object = None,
    managed_mcp_tools: list | None = None,
) -> list:
    """Instantiate configured tools for ``jarvis serve`` and wire dependencies."""
    import openjarvis.tools  # noqa: F401  # trigger registration
    from openjarvis.core.registry import ToolRegistry
    from openjarvis.tools._paths import file_tool_kwargs
    from openjarvis.tools._stubs import BaseTool

    allowed, tools_configured = _resolve_allowed_tools(config)

    tools = []
    for name in ToolRegistry.keys():
        if name not in allowed:
            continue
        tool_cls = ToolRegistry.get(name)
        if isinstance(tool_cls, type) and issubclass(tool_cls, BaseTool):
            tools.append(tool_cls(**file_tool_kwargs(name, config)))
        elif isinstance(tool_cls, BaseTool):
            tools.append(tool_cls)

    _inject_serve_tool_deps(
        tools,
        engine=engine,
        model_name=model_name,
        memory_backend=memory_backend,
        channel_backend=channel_backend,
    )

    mcp_tools = managed_mcp_tools or []
    if tools_configured:
        mcp_tools = [tool for tool in mcp_tools if tool.spec.name in allowed]
    if mcp_tools:
        existing = {t.spec.name for t in tools}
        for t in mcp_tools:
            if t.spec.name not in existing:
                tools.append(t)
                existing.add(t.spec.name)

    return tools


def _unique_model_ids(model_ids: list[str]) -> list[str]:
    """Return model ids in first-seen order without duplicates."""
    unique: list[str] = []
    seen: set[str] = set()
    for model_id in model_ids:
        if model_id and model_id not in seen:
            seen.add(model_id)
            unique.append(model_id)
    return unique


def _safe_list_models(engine: object) -> list[str]:
    try:
        list_models = getattr(engine, "list_models")
        return list(list_models())
    except Exception as exc:
        logger.debug("Failed to list models for selected server engine: %s", exc)
        return []


def _resolve_server_model(
    requested_model: str | None,
    *,
    config: object,
    engine_name: str,
    engine: object,
    all_models: dict[str, list[str]],
) -> str:
    """Pick a startup model that is present on the active server engine.

    CLI ``--model`` remains authoritative. For config-driven startup, prefer the
    configured server/default model only when the active engine can actually
    serve it; otherwise use ``intelligence.fallback_model`` or the first
    reachable model. This prevents MLX-preferred configs from hiding a healthy
    Ollama fallback behind an empty/incorrect model map.
    """
    if requested_model:
        return requested_model

    candidates = [
        getattr(config.server, "model", ""),
        getattr(config.intelligence, "default_model", ""),
        getattr(config.intelligence, "fallback_model", ""),
    ]
    available = _unique_model_ids(
        _safe_list_models(engine) + list(all_models.get(engine_name, []))
    )

    for candidate in candidates:
        if candidate and (not available or candidate in available):
            return candidate

    return available[0] if available else ""


@click.command()
@click.option("--host", default=None, help="Bind address (default: config).")
@click.option(
    "--port",
    default=None,
    type=int,
    help="Port number (default: config).",
)
@click.option("-e", "--engine", "engine_key", default=None, help="Engine backend.")
@click.option("-m", "--model", "model_name", default=None, help="Default model.")
@click.option(
    "-a",
    "--agent",
    "agent_name",
    default=None,
    help="Agent for chat requests (simple, orchestrator, react, openhands).",
)
@click.pass_context
def serve(
    ctx: click.Context,
    host: str | None,
    port: int | None,
    engine_key: str | None,
    model_name: str | None,
    agent_name: str | None,
) -> None:
    """Start the OpenAI-compatible API server."""
    print_banner(quiet=(ctx.obj or {}).get("quiet", False))
    console = Console(stderr=True)

    # Check for server dependencies
    try:
        import uvicorn  # noqa: F401
        from fastapi import FastAPI  # noqa: F401
    except ImportError:
        console.print(
            "[red bold]Server dependencies not installed.[/red bold]\n\n"
            "Install the server extra:\n"
            "  [cyan]uv sync --extra server[/cyan]"
        )
        sys.exit(1)

    # On hosts with an ephemeral disk (e.g. Render free), bring back the
    # OpenJarvis home from the newest encrypted snapshot *before* anything
    # reads config, credentials or opens a database. No-op unless the
    # OPENJARVIS_BACKUP_* variables are set.
    from openjarvis.server.persistence import init_from_env as _init_backups

    backup_manager = _init_backups(get_config_dir())
    if backup_manager is not None:
        console.print(
            f"  Backup: [cyan]{backup_manager.status.restore}[/cyan] "
            f"({backup_manager.status.repo})"
        )

    # Tool credentials saved through the browser UI live in the OpenJarvis
    # credential store. Restore them before engines and tools are constructed
    # so availability checks and tool instances see the same environment.
    inject_credentials()

    config = load_config()

    # Resolve host/port from CLI args or config
    bind_host = host or config.server.host
    bind_port = port if port is not None else config.server.port

    # Set up engine
    register_builtin_models()
    bus = EventBus(record_history=False)

    # Set up telemetry
    telem_store = None
    if config.telemetry.enabled:
        try:
            from pathlib import Path

            from openjarvis.telemetry.store import TelemetryStore

            db_path = Path(config.telemetry.db_path).expanduser()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            telem_store = TelemetryStore(str(db_path))
            telem_store.subscribe_to_bus(bus)
        except Exception as exc:
            logger.debug("Telemetry store init failed: %s", exc)

    # Select with the model we'll actually serve so an engine that can't
    # serve it (e.g. the cloud fallback without the matching provider key) is
    # skipped rather than chosen and failing per-request later (see #532).
    selection_model = (
        model_name or config.server.model or config.intelligence.default_model or None
    )
    resolved = get_engine(config, engine_key, model=selection_model)
    if resolved is None:
        console.print(
            "[red bold]No inference engine available.[/red bold]\n\n"
            "Make sure an engine is running."
        )
        sys.exit(1)

    engine_name, engine = resolved

    # Apply security guardrails
    from openjarvis.security import setup_security

    sec = setup_security(config, engine, bus)
    engine = sec.engine

    # If cloud API keys are set, prepare a cloud engine. We build the
    # MultiEngine after local discovery so healthy local fallbacks such as
    # Ollama stay visible even when the configured preferred engine is MLX.
    cloud_engine = None
    _has_cloud = (
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
    )
    if _has_cloud and engine_name != "cloud":
        try:
            from openjarvis.engine.cloud import CloudEngine

            cloud_engine = CloudEngine()
            if cloud_engine.health():
                console.print("  Cloud:  [cyan]enabled[/cyan] (API keys detected)")
            else:
                console.print(
                    "  Cloud:  [yellow]keys set but packages missing[/yellow] "
                    "(run: uv sync --extra inference-cloud --extra inference-google)"
                )
        except Exception as exc:
            logger.debug("Cloud engine init failed: %s", exc)

    # Wrap engine with InstrumentedEngine for telemetry recording
    try:
        from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

        energy_mon = None
        try:
            from openjarvis.telemetry.energy_monitor import create_energy_monitor

            energy_mon = create_energy_monitor()
            if energy_mon is not None:
                console.print(
                    f"  Energy: [cyan]{energy_mon.vendor().value}[/cyan] "
                    f"({energy_mon.energy_method()})"
                )
        except Exception as exc:
            logger.debug("Energy monitor creation failed: %s", exc)

        engine = InstrumentedEngine(engine, bus, energy_monitor=energy_mon)
    except Exception as exc:
        logger.debug("Engine instrumentation failed: %s", exc)

    # Discover models
    all_engines = discover_engines(config)
    all_models = discover_models(all_engines)
    for ek, model_ids in all_models.items():
        merge_discovered_models(ek, model_ids)

    multi_entries = [(engine_name, engine)]
    for discovered_name, discovered_engine in all_engines:
        if discovered_name != engine_name:
            multi_entries.append((discovered_name, discovered_engine))
    if cloud_engine is not None:
        multi_entries.append(("cloud", cloud_engine))

    if len(multi_entries) > 1:
        from openjarvis.engine.multi import MultiEngine

        engine = MultiEngine(multi_entries)
        engine_name = "multi"
        all_models[engine_name] = engine.list_models()
        merge_discovered_models(engine_name, all_models[engine_name])

    # Enforce OPENJARVIS_BUDGET_* limits on every model call. Wrapping the
    # final engine covers chat routes, agents and the scheduler alike, since
    # they all receive this object.
    from openjarvis.server.budget import wrap_engine_if_configured

    engine = wrap_engine_if_configured(engine, get_config_dir())
    if engine.__class__.__name__ == "BudgetGuardEngine":
        console.print("  Budget: [cyan]limits active[/cyan] (GET /v1/budget)")

    # Resolve model
    configured_model = (
        model_name or config.server.model or config.intelligence.default_model
    )
    model_name = _resolve_server_model(
        model_name,
        config=config,
        engine_name=engine_name,
        engine=engine,
        all_models=all_models,
    )
    if configured_model and model_name and model_name != configured_model:
        console.print(
            "[yellow]Configured model "
            f"{configured_model!r} is not reachable; using {model_name!r}.[/yellow]"
        )
    if not model_name:
        console.print(
            "[red]No model available on any reachable engine.[/red]\n\n"
            "Start an inference backend and make sure it lists at least one model.\n"
            "For Ollama: [cyan]ollama serve[/cyan] and "
            "[cyan]ollama pull qwen3.5:9b[/cyan].\n"
            "For MLX: start the MLX OpenAI-compatible server on the configured host."
        )
        sys.exit(1)

    # Set up the memory backend before resolving agent and channel tools so
    # storage/retrieval tools receive a live backend. ``context_from_memory``
    # controls only prompt-context injection, so disabling it must not leave
    # explicit memory_* tools with a null backend. Built before the scheduler so
    # AgentExecutor can reuse it.
    memory_backend = None
    try:
        import openjarvis.tools.storage  # noqa: F401
        from openjarvis.core.registry import MemoryRegistry

        mem_key = config.memory.default_backend
        if MemoryRegistry.contains(mem_key):
            memory_backend = MemoryRegistry.create(
                mem_key,
                db_path=config.memory.db_path,
            )
            console.print("  Memory:    [cyan]active[/cyan]")
    except Exception as exc:
        logger.debug("Memory backend init failed: %s", exc)

    # Resolve agent
    agent = None
    agent_key = agent_name or config.server.agent
    # Tool instances resolved for the primary agent are reused below to build
    # the scheduler's ToolExecutor — avoiding a second full SystemBuilder.build()
    # (which would re-discover the engine, re-resolve tools, re-open the channel,
    # etc.). See the scheduler block near the bottom of this function (#263).
    resolved_tools: list = []
    managed_mcp_tools: list = []
    mcp_clients: list = []
    try:
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        managed_mcp_tools, mcp_clients = load_mcp_tools_from_config(
            config.tools.mcp, config_dir=config._config_dir
        )
    except Exception as exc:
        logger.warning("Managed-agent MCP tools failed to load: %s", exc)

    if agent_key:
        try:
            import openjarvis.agents  # noqa: F401
            from openjarvis.core.registry import AgentRegistry

            if AgentRegistry.contains(agent_key):
                agent_cls = AgentRegistry.get(agent_key)
                agent_kwargs = {"bus": bus}

                # Load tools for agents that support them
                if getattr(agent_cls, "accepts_tools", False):
                    agent_kwargs["agent_id"] = agent_key
                    if sec.capability_policy is not None:
                        agent_kwargs["capability_policy"] = sec.capability_policy
                    if sec.rate_limiter is not None:
                        agent_kwargs["rate_limiter"] = sec.rate_limiter
                    tools = _build_serve_tools(
                        config,
                        engine=engine,
                        model_name=model_name,
                        memory_backend=memory_backend,
                        managed_mcp_tools=managed_mcp_tools,
                    )

                    if tools:
                        agent_kwargs["tools"] = tools
                    # Reuse these for the scheduler's ToolExecutor (#263).
                    resolved_tools = tools

                if getattr(agent_cls, "accepts_tools", False):
                    agent_kwargs["max_turns"] = config.agent.max_turns

                from openjarvis.security.runtime import agent_security_kwargs

                agent_kwargs.update(
                    agent_security_kwargs(
                        agent_cls,
                        capability_policy=sec.capability_policy,
                        rate_limiter=sec.rate_limiter,
                        agent_id=agent_key,
                    )
                )

                # Wire the SystemPromptBuilder so SOUL.md / MEMORY.md / USER.md
                # reach the model on the SERVE path too. ``ask.py`` has done
                # this since the persona system landed; ``serve.py`` never did,
                # so an agent served over HTTP silently answered as a generic
                # assistant while the same agent via the CLI kept its persona.
                # Guarded so agents with specialized prompt machinery must opt
                # in by explicitly naming and forwarding the kwarg.
                import inspect as _inspect

                if (
                    "prompt_builder"
                    in _inspect.signature(agent_cls.__init__).parameters
                ):
                    from openjarvis.prompt.builder import SystemPromptBuilder

                    agent_kwargs["prompt_builder"] = SystemPromptBuilder(
                        agent_template=config.agent.default_system_prompt or "",
                        memory_files_config=config.memory_files,
                        system_prompt_config=config.system_prompt,
                    )

                agent = agent_cls(engine, model_name, **agent_kwargs)
                from openjarvis.security.runtime import wire_agent_security

                wire_agent_security(
                    agent,
                    bus=bus,
                    capability_policy=sec.capability_policy,
                    rate_limiter=sec.rate_limiter,
                    agent_id=agent_key,
                )
                # Pin MCP transports to the agent's lifetime so HTTP
                # connections don't close mid-request (#461).
                if mcp_clients:
                    agent._mcp_clients = mcp_clients
        except Exception as exc:
            import traceback

            console.print(f"[yellow]Agent '{agent_key}' failed to load: {exc}[/yellow]")
            traceback.print_exc()

    # Set up channel backend if enabled
    channel_bridge = None
    if config.channel.enabled and config.channel.default_channel:
        try:
            from openjarvis.system import SystemBuilder

            # Reuse _resolve_channel logic from SystemBuilder
            sb = SystemBuilder(config)
            sb._bus = bus
            channel_bridge = sb._resolve_channel(config, bus)
            if channel_bridge is not None:
                channel_bridge.connect()
                console.print(
                    f"  Channel: [cyan]{config.channel.default_channel}[/cyan]"
                )
                # Reconnect the channel if its listener dies, so the server
                # stays controllable from the phone (24/7 operation).
                from openjarvis.server.channel_watchdog import (
                    start_channel_watchdog,
                )

                start_channel_watchdog(channel_bridge)
        except Exception as exc:
            # console output bypasses logging; scrub tokens explicitly.
            from openjarvis.security.credential_stripper import CredentialStripper

            console.print(
                "[yellow]Channel failed to start: "
                f"{CredentialStripper().strip(str(exc))}[/yellow]"
            )
            channel_bridge = None

    # Wire channel messages → agent / engine (per-chat session isolation)
    if channel_bridge is not None:
        _inject_serve_tool_deps(
            resolved_tools,
            engine=engine,
            model_name=model_name,
            memory_backend=memory_backend,
            channel_backend=channel_bridge,
        )

        from openjarvis.system import JarvisSystem

        channel_agent = config.channel.default_agent or agent_key or "simple"

        _channel_tools: list = []
        if channel_agent:
            try:
                import openjarvis.agents  # noqa: F401
                from openjarvis.core.registry import AgentRegistry

                if AgentRegistry.contains(channel_agent):
                    _ch_cls = AgentRegistry.get(channel_agent)
                    if getattr(_ch_cls, "accepts_tools", False):
                        _channel_tools = _build_serve_tools(
                            config,
                            engine=engine,
                            model_name=model_name,
                            memory_backend=memory_backend,
                            channel_backend=channel_bridge,
                            managed_mcp_tools=managed_mcp_tools,
                        )
            except Exception as exc:
                logger.warning("Channel tools failed to load: %s", exc)

        _wire_system = JarvisSystem(
            config=config,
            bus=bus,
            engine=engine,
            engine_key=engine_name,
            model=model_name,
            agent_name=channel_agent,
            tools=_channel_tools,
            mcp_tools=managed_mcp_tools,
            memory_backend=memory_backend,
            _mcp_clients=mcp_clients,
            capability_policy=sec.capability_policy,
            audit_logger=sec.audit_logger,
            rate_limiter=sec.rate_limiter,
        )
        _enable_telegram_voice(channel_bridge)
        _telegram_tasks = _start_telegram_tasks(
            config, channel_bridge, _wire_system, channel_agent
        )
        if _telegram_tasks is not None:
            _wire_system.wire_channel(
                channel_bridge, command_handler=_telegram_tasks.handle
            )
        else:
            _wire_system.wire_channel(channel_bridge)

    # Set up speech backend
    speech_backend = None
    try:
        from openjarvis.speech._discovery import get_speech_backend

        speech_backend = get_speech_backend(config)
        if speech_backend:
            console.print(f"  Speech: [cyan]{speech_backend.backend_id}[/cyan]")
    except Exception as exc:
        logger.debug("Speech backend discovery failed: %s", exc)

    # Create app
    from openjarvis.server.app import create_app

    # Automatic long-term memory service (background fact extraction).
    memory_service = None
    try:
        from openjarvis.memory import build_memory_service

        memory_service = build_memory_service(
            config,
            engine,
            model_name,
            event_bus=bus,
        )
        if memory_service is not None:
            memory_service.start()
            console.print("  Memory svc: [cyan]active[/cyan]")
    except Exception as exc:
        logger.debug("Memory service init failed: %s", exc)
        memory_service = None

    # Set up agent manager
    agent_manager = None
    if config.agent_manager.enabled:
        try:
            from openjarvis.agents.manager import AgentManager

            am_db = config.agent_manager.db_path or str(get_config_dir() / "agents.db")
            # The server owns the scheduler and is the authoritative tick
            # runner — on boot it holds no locks, so it (and only it) sweeps
            # any zombie running→idle left by a previous crash.
            agent_manager = AgentManager(db_path=am_db, clear_stale_running=True)
        except Exception as exc:
            logger.debug("Agent manager init failed: %s", exc)

    # Set up agent scheduler for cron/interval agents
    agent_scheduler = None
    if agent_manager is not None:
        try:
            from openjarvis.agents.executor import AgentExecutor
            from openjarvis.agents.scheduler import AgentScheduler

            _trace_store = None
            try:
                if config.traces.enabled:
                    from openjarvis.traces.store import TraceStore

                    _trace_store = TraceStore(db_path=config.traces.db_path)
            except Exception:
                pass

            executor = AgentExecutor(
                manager=agent_manager,
                event_bus=bus,
                trace_store=_trace_store,
            )
            # Reuse the components already built inline above instead of a
            # second full SystemBuilder.build() — the original double-build
            # re-discovered the engine, re-instrumented it, re-resolved tools,
            # re-opened the channel and re-created the agent manager, costing
            # ~30-40s on top of an already-paid startup (#263). The executor
            # only reads engine/model/config/memory_backend/tool_executor/
            # session_store/channel_backend from the system (see
            # AgentExecutor), all of which are wired here.
            from openjarvis.sessions.session import SessionStore
            from openjarvis.system import JarvisSystem
            from openjarvis.tools._stubs import ToolExecutor

            _sched_session_store = None
            if config.sessions.enabled:
                try:
                    from pathlib import Path as _SchedPath

                    _sched_session_store = SessionStore(
                        db_path=_SchedPath(config.sessions.db_path).expanduser(),
                        max_age_hours=config.sessions.max_age_hours,
                        consolidation_threshold=(
                            config.sessions.consolidation_threshold
                        ),
                    )
                except Exception as exc:
                    logger.debug("Scheduler session store init failed: %s", exc)

            _sched_tool_executor = (
                ToolExecutor(
                    resolved_tools,
                    bus,
                    capability_policy=sec.capability_policy,
                    agent_id=agent_key or "scheduler",
                    rate_limiter=sec.rate_limiter,
                )
                if resolved_tools
                else None
            )

            system = JarvisSystem(
                config=config,
                bus=bus,
                engine=engine,
                engine_key=engine_name,
                model=model_name,
                agent=agent,
                agent_name=agent_key or "",
                tools=resolved_tools,
                mcp_tools=managed_mcp_tools,
                tool_executor=_sched_tool_executor,
                memory_backend=memory_backend,
                # Scheduled agent runs resolve their channel_send tool from
                # system.channel_backend; without this they cannot deliver
                # to the already-connected channel (e.g. Telegram).
                channel_backend=channel_bridge,
                telemetry_store=telem_store,
                trace_store=_trace_store,
                session_store=_sched_session_store,
                capability_policy=sec.capability_policy,
                audit_logger=sec.audit_logger,
                rate_limiter=sec.rate_limiter,
                agent_manager=agent_manager,
                agent_executor=executor,
                _mcp_clients=mcp_clients,
            )
            executor.set_system(system)

            from openjarvis.coordination import LeaseGuard

            _coord = _coordination_store()
            agent_scheduler = AgentScheduler(
                manager=agent_manager,
                executor=executor,
                event_bus=bus,
                coordination=_coord,
                lease=(
                    LeaseGuard(_coord, "agent-scheduler")
                    if _coord is not None
                    else None
                ),
            )
            for ag in agent_manager.list_agents():
                sched_type = ag.get("config", {}).get("schedule_type", "manual")
                if sched_type in ("cron", "interval") and ag["status"] not in (
                    "archived",
                    "error",
                ):
                    agent_scheduler.register_agent(ag["id"])
            agent_scheduler.start()
            console.print("  Scheduler: [cyan]active[/cyan]")
        except Exception as exc:
            # Visible at the default level: without a scheduler no cron or
            # interval agent ever runs. Type only; messages may hold paths.
            logger.warning("Agent scheduler init failed: %s", type(exc).__name__)
            logger.debug("Agent scheduler init failure detail", exc_info=True)

    # --- Channel Gateway: API key, sessions, ChannelBridge ---
    import os as _os

    api_key = _os.environ.get("OPENJARVIS_API_KEY", "")
    if not api_key:
        try:
            import tomllib

            _cfg_path = str(get_config_dir() / "config.toml")
            with open(_cfg_path, "rb") as _f:
                _raw = tomllib.load(_f)
            api_key = _raw.get("server", {}).get("auth", {}).get("api_key", "")
        except (FileNotFoundError, ImportError):
            pass

    from openjarvis.server.auth_middleware import check_bind_safety

    check_bind_safety(bind_host, api_key=api_key)
    if api_key and len(api_key) < 12 and bind_host not in ("127.0.0.1", "::1"):
        console.print(
            "[yellow bold]WARNING:[/yellow bold] OPENJARVIS_API_KEY is shorter "
            "than 12 characters. It is the password for this exposed server; "
            "use a longer one."
        )

    # Log credential status at startup
    from openjarvis.core.credentials import TOOL_CREDENTIALS, get_credential_status

    _cred_parts = []
    for _tool_name in sorted(TOOL_CREDENTIALS):
        _status = get_credential_status(_tool_name)
        _set = sum(1 for v in _status.values() if v)
        _total = len(_status)
        if _set > 0:
            _cred_parts.append(f"{_tool_name}: {_set}/{_total} keys")
    if _cred_parts:
        logger.info("Credentials loaded — %s", ", ".join(_cred_parts))

    webhook_config = {
        "twilio_auth_token": _os.environ.get("TWILIO_AUTH_TOKEN", ""),
        "bluebubbles_password": _os.environ.get("BLUEBUBBLES_PASSWORD", ""),
        "whatsapp_verify_token": _os.environ.get("WHATSAPP_VERIFY_TOKEN", ""),
        "whatsapp_app_secret": _os.environ.get("WHATSAPP_APP_SECRET", ""),
    }

    # Wrap existing channel in ChannelBridge orchestrator
    if channel_bridge is not None:
        try:
            from openjarvis.server.channel_bridge import (
                ChannelBridge,
            )
            from openjarvis.server.session_store import (
                SessionStore,
            )

            session_store = SessionStore()
            channels = {channel_bridge.channel_id: channel_bridge}
            channel_bridge = ChannelBridge(
                channels=channels,
                session_store=session_store,
                bus=bus,
                system=None,
                agent_manager=agent_manager,
            )
        except Exception as exc:
            logger.debug("ChannelBridge init skipped: %s", exc)

    cors_origins = _resolve_server_cors_origins(config.server.cors_origins)
    app = create_app(
        engine,
        model_name,
        agent=agent,
        bus=bus,
        engine_name=engine_name,
        agent_name=agent_key or "",
        channel_bridge=channel_bridge,
        config=config,
        memory_backend=memory_backend,
        own_memory_backend=memory_backend is not None,
        memory_service=memory_service,
        speech_backend=speech_backend,
        agent_manager=agent_manager,
        agent_scheduler=agent_scheduler,
        mcp_tools=managed_mcp_tools,
        mcp_clients=mcp_clients,
        capability_policy=sec.capability_policy,
        rate_limiter=sec.rate_limiter,
        audit_logger=sec.audit_logger,
        api_key=api_key,
        webhook_config=webhook_config,
        cors_origins=cors_origins,
    )

    _mount_shortcut(
        app,
        locals().get("_wire_system"),
        locals().get("_telegram_tasks"),
        locals().get("channel_agent"),
    )

    console.print(
        f"[green]Starting OpenJarvis API server[/green]\n"
        f"  Engine: [cyan]{engine_name}[/cyan]\n"
        f"  Model:  [cyan]{model_name}[/cyan]\n"
        f"  Agent:  [cyan]{agent_key or 'none'}[/cyan]\n"
        f"  URL:    [cyan]http://{bind_host}:{bind_port}[/cyan]"
    )

    # Warn about wildcard CORS on non-loopback
    import ipaddress as _ipa

    try:
        _is_loop = _ipa.ip_address(bind_host).is_loopback
    except ValueError:
        _is_loop = bind_host in ("localhost", "")

    if not _is_loop and "*" in cors_origins:
        console.print(
            "[yellow bold]WARNING:[/yellow bold] Wildcard CORS with credentials "
            "enabled on non-loopback interface. This allows any website to make "
            "authenticated requests to your instance."
        )

    if backup_manager is not None:
        # Mounted ahead of the SPA catch-all so /v1/system/backup is not
        # answered with index.html.
        from openjarvis.server.backup_routes import mount as _mount_backup

        _mount_backup(app, backup_manager)

    # Free-tier hosts sleep without inbound traffic, which would also stop
    # the agent scheduler. Opt-in self-ping via OPENJARVIS_KEEPALIVE=1.
    from openjarvis.server.keepalive import KeepAlive

    keepalive = KeepAlive.from_env()
    if keepalive is not None:
        keepalive.start()
        console.print(f"  Keep-alive: [cyan]{keepalive.url}[/cyan]")

    from openjarvis.server.daemon import run_server

    try:
        run_server(app, host=bind_host, port=bind_port, log_level="info")
    finally:
        if backup_manager is not None:
            # Normally already done by the app's shutdown hook (see
            # backup_routes.mount); covers start-up failures. Idempotent.
            backup_manager.stop(final_backup=True)
