"""Bounded deterministic team orchestration. No model, network, tools or scheduler."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from time import monotonic
from types import MappingProxyType

WORKFLOWS = ("planning", "content", "briefing")
MAX_AGENTS = 5
MAX_JOBS = 4
MAX_DEPTH = 2
MAX_SECONDS = 2
LEADS = MappingProxyType(
    {
        "planning": "planning_lead",
        "content": "content_lead",
        "briefing": "briefing_lead",
    }
)
ROLES = ("coordinator", "supervisor", *LEADS.values(), "specialist", "reviewer")
LABELS = {
    "coordinator": "Koordinator",
    "supervisor": "Aufsicht",
    "planning_lead": "Aufgabenleiter",
    "content_lead": "Content-Leiter",
    "briefing_lead": "Briefing-Leiter",
    "specialist": "Ausarbeitung",
    "reviewer": "Qualitätsprüfung",
}


# Only these locally implemented jobs are available to team agents. There
# is intentionally no capability for account administration, credentials,
# recovery, access/permission changes, arbitrary tools, code or network.
JOB_CAPABILITIES = MappingProxyType(
    {
        "coordinator": frozenset({"coordinate"}),
        "supervisor": frozenset(),
        **{role: frozenset({"delegate"}) for role in LEADS.values()},
        "specialist": frozenset({"draft"}),
        "reviewer": frozenset({"review"}),
    }
)


@dataclass
class AgentProgress:
    status: str = "waiting"
    jobs: int = 0


@dataclass(frozen=True)
class Agent:
    # Identity and role are fixed when the trusted orchestrator creates the
    # agent. Its runtime progress is the only mutable state.
    id: str
    role: str
    parent: str | None
    depth: int
    _progress: AgentProgress = field(default_factory=AgentProgress, compare=False)

    @property
    def status(self):
        return self._progress.status

    @property
    def jobs(self):
        return self._progress.jobs


class Team:
    """Agents can create instances only from a fixed role allowlist.

    All responsibilities are finite, deterministic functions; text is data,
    never executable instructions. The supervisor audits actual jobs and limits.
    """

    def __init__(self, title: str, description: str, workflow: str):
        if workflow not in WORKFLOWS:
            raise ValueError("invalid workflow")
        self.title, self.description, self.workflow = title, description, workflow
        self.agents: dict[str, Agent] = {}
        self.queue: deque[tuple[str, str, str]] = deque()
        self.events: list[dict] = []
        self.assigned = self.completed = self.checks = 0
        self.artifact = ""
        self.questions: list[str] = []
        self.reviewed = False
        self.failure = None
        self.started = monotonic()
        self.coordinator = self._spawn("coordinator", None)
        self.supervisor = self._spawn("supervisor", None)

    def _event(self, agent: Agent, action: str, target: Agent | None = None):
        event = {"agent": agent.id, "action": action}
        if target:
            event["target"] = target.id
        self.events.append(event)

    def _is_member(self, agent: Agent):
        # Equal-but-new or foreign Team objects cannot inherit an identity.
        return self.agents.get(agent.id) is agent

    def _spawn(self, role: str, parent: Agent | None):
        if parent is not None and not self._is_member(parent):
            raise ValueError("agent identity or permission")
        depth = parent.depth + 1 if parent else 0
        allowed = (
            (parent is None and role in {"coordinator", "supervisor"})
            or (
                parent is not None
                and parent.role == "coordinator"
                and role == LEADS[self.workflow]
            )
            or (
                parent is not None
                and parent.role == LEADS[self.workflow]
                and role in {"specialist", "reviewer"}
            )
        )
        if (
            not allowed
            or role not in ROLES
            or depth > MAX_DEPTH
            or len(self.agents) >= MAX_AGENTS
            or any(a.role == role for a in self.agents.values())
        ):
            raise ValueError("agent limit or permission")
        a = Agent(
            f"a{len(self.agents) + 1}", role, parent.id if parent else None, depth
        )
        self.agents[a.id] = a
        if parent:
            self._event(parent, "created_agent", a)
        return a

    def _can_assign(self, sender: Agent, target: Agent, job: str):
        if not self._is_member(sender) or not self._is_member(target):
            return False
        permitted = {
            ("coordinator", "coordinator", "coordinate"),
            ("coordinator", LEADS[self.workflow], "delegate"),
            (LEADS[self.workflow], "specialist", "draft"),
            ("specialist", "reviewer", "review"),
        }
        return (
            job in JOB_CAPABILITIES.get(target.role, ())
            and (sender.role, target.role, job) in permitted
        )

    def _assign(self, sender: Agent, target: Agent, job: str):
        if (
            not self._can_assign(sender, target, job)
            or self.assigned >= MAX_JOBS
            or target.jobs
            or any(t == target.id for _, t, _ in self.queue)
        ):
            raise ValueError("job limit or permission")
        self.assigned += 1
        self.queue.append((sender.id, target.id, job))
        self._event(sender, "assigned_job", target)

    def _draft(self):
        # Split only user-provided details into manageable work items.
        details = [
            x.strip(" -•\t") for x in self.description.split("\n") if x.strip(" -•\t")
        ]
        details = details[:5]
        if not details:
            self.questions.append(
                "Welches konkrete Ergebnis oder welche Angaben soll das Team verwenden?"
            )
        detail_text = (
            "\n".join(f"• {x}" for x in details) or "• Noch keine Details angegeben."
        )
        if self.workflow == "planning":
            body = (
                "Priorität und Frist sind vom Nutzer festzulegen.\n"
                "1. Ziel und Erfolgskriterium festlegen.\n"
                f"2. Eingaben einzeln prüfen:\n{detail_text}\n"
                "3. Je Eingabe einen überprüfbaren Arbeitsschritt festlegen.\n"
                "4. Ergebnis gegen das Ziel prüfen; offene Punkte dokumentieren."
            )
        elif self.workflow == "content":
            body = (
                f"Hook: Was solltest du über {self.title} wissen?\n"
                "0–3 s: Hook. 3–10 s: Thema erklären. 10–22 s: "
                f"Diese Angaben als Beispiele prüfen und zeigen:\n{detail_text}\n"
                "22–30 s: Fazit und Zuschauerfrage.\n"
                "Vor dem Veröffentlichen: Fakten, Rechte und Datenschutz selbst prüfen."
            )
        else:
            body = (
                f"Ausgangslage (deine Angaben):\n{detail_text}\n"
                "Entscheidung: gewünschtes Ergebnis bestätigen.\n"
                "Nächste Aktion: einen Verantwortlichen und eine Frist bestimmen.\n"
                "Offene Fragen vor externer Umsetzung klären."
            )
        self.artifact = (
            f"{self.title}\n\n{body}\n\n"
            "Regelbasierte Arbeitsvorlage; keine KI-Anfrage oder externe Ausführung."
        )

    def _perform(self, agent: Agent, job: str):
        if not self._is_member(agent) or job not in JOB_CAPABILITIES.get(
            agent.role, ()
        ):
            raise ValueError("job capability denied")
        if job == "coordinate":
            lead = self._spawn(LEADS[self.workflow], agent)
            self._assign(agent, lead, "delegate")
        elif job == "delegate":
            specialist = self._spawn("specialist", agent)
            self._spawn("reviewer", agent)
            self._assign(agent, specialist, "draft")
        elif job == "draft":
            self._draft()
            reviewer = next(a for a in self.agents.values() if a.role == "reviewer")
            self._assign(agent, reviewer, "review")
        elif job == "review":
            if not self.artifact or len(self.artifact) > 4000:
                raise ValueError("missing or oversized artifact")
            if self.title not in self.artifact:
                raise ValueError("missing task context")
            self.reviewed = True
        else:
            raise ValueError("unsupported job")

    def _audit_progress(self):
        self.checks += 1
        self._event(self.supervisor, "checked_progress")
        targets = [target for _, target, _ in self.queue]
        if (
            len(self.agents) > MAX_AGENTS
            or self.assigned > MAX_JOBS
            or self.completed > self.assigned
            or len(targets) != len(set(targets))
            or self.assigned != self.completed + len(targets)
            or any(
                sender not in self.agents
                or target not in self.agents
                or self.agents[target].status != "waiting"
                or not self._can_assign(self.agents[sender], self.agents[target], job)
                for sender, target, job in self.queue
            )
        ):
            self.failure = "invalid_progress"
            return False
        return True

    def run(self):
        self.supervisor._progress.status = "working"
        self._event(self.supervisor, "started")
        self._assign(self.coordinator, self.coordinator, "coordinate")
        while self.queue:
            if monotonic() - self.started >= MAX_SECONDS or self.completed >= MAX_JOBS:
                self.failure = "limit_reached"
                break
            sender, target, job = self.queue.popleft()
            if (
                sender not in self.agents
                or target not in self.agents
                or self.agents[target].status != "waiting"
                or not self._can_assign(self.agents[sender], self.agents[target], job)
            ):
                self.failure = "job_permission_denied"
                break
            agent = self.agents[target]
            agent._progress.status = "working"
            self._event(agent, "started")
            try:
                self._perform(agent, job)
            except Exception:
                # Do not log user text, exceptions or retry forever.
                agent._progress.status = "blocked"
                self._event(agent, "blocked")
                self.failure = "worker_failed"
                break
            agent._progress.status = "done"
            agent._progress.jobs += 1
            self.completed += 1
            self._event(agent, "completed")
            if not self._audit_progress():
                break

        # Supervisor audits actual work, rather than a timer or fictional
        # background activity. Any incomplete agent is marked blocked.
        for a in self.agents.values():
            if a.id != self.supervisor.id and a.status != "done":
                if a.status != "blocked":
                    a._progress.status = "blocked"
                    self._event(a, "blocked")
        clean = (
            not self.failure
            and self.completed == self.assigned == MAX_JOBS
            and not self.queue
            and self.reviewed
            and self.checks == self.completed
            and bool(self.artifact)
            and monotonic() - self.started < MAX_SECONDS
        )
        self.supervisor._progress.status = "done" if clean else "blocked"
        self._event(self.supervisor, "completed" if clean else "blocked")
        return {
            "workflow": self.workflow,
            "status": ("needs_input" if self.questions else "completed")
            if clean
            else "blocked",
            "ai_calls": 0,
            "external_actions": 0,
            "jobs_assigned": self.assigned,
            "jobs_completed": self.completed,
            "agents": [
                {
                    "id": a.id,
                    "role": a.role,
                    "name": LABELS[a.role],
                    "created_by": a.parent,
                    "status": a.status,
                    "jobs_completed": a.jobs,
                }
                for a in self.agents.values()
            ],
            "events": self.events,
            "supervisor": {
                "status": self.supervisor.status,
                "reviewed": self.reviewed,
                "checks": self.checks,
                "blocked": not clean,
                "reason": self.failure or (None if clean else "incomplete"),
            },
            "questions": self.questions if clean else [],
            "result": self.artifact if clean else "",
        }


def run_team(title: str, description: str, workflow: str):
    return Team(title, description, workflow).run()
