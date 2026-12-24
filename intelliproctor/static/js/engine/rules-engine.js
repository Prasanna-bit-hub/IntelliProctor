// Rule engine: turns per-frame conditions into events with a start, an end and a duration.
//
// Pure module (no DOM, no network), driven entirely by rules.json, so the same logic runs in
// the browser and under `node --test`.
//
//   const engine = new RuleEngine(rules, { onEvent });
//   engine.update(now, { no_face: true, gaze_away: false });   // condition-based rules
//   engine.trigger("copy_paste", now, { action: "paste" });    // one-off rules
//
// Semantics per rule (see rules.json):
//   persist_ms   the condition must hold this long before an event starts. The event's start
//                time is when the condition first became true, not when it was confirmed.
//   cooldown_ms  minimum gap between the end of one event and the start of the next.
//   grace        rules with persist_ms > 0 tolerate brief dropouts (detection.event_end_grace_ms)
//                before ending or resetting; event-driven rules (persist_ms = 0) end at once.
//
// Emitted events (via onEvent):
//   { kind: "start", id, type, startedAt, durationMs, meta }   condition confirmed
//   { kind: "end",   id, type, startedAt, durationMs, meta }   condition cleared
//   { kind: "instant", id, type, startedAt, durationMs: 0, meta }

const defaultId = () =>
  globalThis.crypto?.randomUUID
    ? globalThis.crypto.randomUUID()
    : `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

function freshState() {
  return {
    pendingSince: null, // condition true since (not yet an event)
    lastTrueAt: null,
    falseSince: null,
    event: null, // { id, startedAt, meta }
    lastEndAt: -Infinity,
  };
}

export class RuleEngine {
  constructor(rules, { onEvent = () => {}, makeId = defaultId } = {}) {
    if (!rules?.rules) throw new Error("RuleEngine needs the rules.json document");
    this.rules = rules.rules;
    this.grace = rules.detection?.event_end_grace_ms ?? 600;
    this.onEvent = onEvent;
    this.makeId = makeId;
    this.state = new Map(Object.keys(this.rules).map((type) => [type, freshState()]));
  }

  /** Feed the latest value of one or more conditions. Types not passed keep their state. */
  update(now, conditions) {
    for (const [type, value] of Object.entries(conditions)) {
      const rule = this.rules[type];
      if (!rule) continue;
      const active = typeof value === "object" && value !== null ? Boolean(value.active) : Boolean(value);
      const meta = typeof value === "object" && value !== null ? value.meta : undefined;
      this.#step(type, rule, this.state.get(type), now, active, meta);
    }
  }

  /** Record a one-off violation (copy/paste, right-click), subject to the rule's cooldown. */
  trigger(type, now, meta) {
    const rule = this.rules[type];
    const st = this.state.get(type);
    if (!rule || !st || st.event) return null;
    if (now - st.lastEndAt < rule.cooldown_ms) return null;
    st.lastEndAt = now;
    const event = { kind: "instant", id: this.makeId(), type, startedAt: now, durationMs: 0, meta };
    this.onEvent(event);
    return event;
  }

  /** End every open event (exam submitted, monitoring stopped). */
  flush(now) {
    for (const [type, st] of this.state) {
      // Still happening -> it lasted until now; already clearing (in grace) -> last seen.
      if (st.event) this.#end(type, st, st.falseSince === null ? now : st.lastTrueAt, now);
      Object.assign(st, freshState(), { lastEndAt: st.lastEndAt });
    }
  }

  /** Ids/types of events currently open (for the UI). */
  active() {
    return [...this.state].filter(([, st]) => st.event).map(([type, st]) => ({ type, ...st.event }));
  }

  #step(type, rule, st, now, active, meta) {
    const grace = rule.persist_ms > 0 ? this.grace : 0;

    if (active) {
      st.falseSince = null;
      st.lastTrueAt = now;
      if (st.event) {
        if (meta) st.event.meta = { ...st.event.meta, ...meta };
        return;
      }
      if (st.pendingSince === null) st.pendingSince = now;
      const persisted = now - st.pendingSince >= rule.persist_ms;
      const cooled = now - st.lastEndAt >= rule.cooldown_ms;
      if (persisted && cooled) {
        // During a cooldown the condition may already have been true for a while: the event
        // still starts no earlier than the end of the cooldown, so events never overlap.
        const startedAt = Math.max(st.pendingSince, st.lastEndAt + rule.cooldown_ms);
        st.event = { id: this.makeId(), startedAt, meta: meta ?? undefined };
        this.onEvent({ kind: "start", id: st.event.id, type, startedAt,
                       durationMs: now - startedAt, meta: st.event.meta });
      }
      return;
    }

    // Condition is false.
    if (st.falseSince === null) st.falseSince = now;
    if (now - st.falseSince < grace) return;
    if (st.event) {
      this.#end(type, st, grace > 0 ? st.lastTrueAt : now, now);
    }
    st.pendingSince = null;
  }

  #end(type, st, endAt, now) {
    const { id, startedAt, meta } = st.event;
    const durationMs = Math.max(0, Math.round(endAt - startedAt));
    st.event = null;
    st.lastEndAt = now;
    this.onEvent({ kind: "end", id, type, startedAt, durationMs, meta });
  }
}
