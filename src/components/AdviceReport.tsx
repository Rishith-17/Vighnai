/**
 * AdviceReport — premium, grouped rendering of the Social Confidence advice.
 *
 * Five user-facing sections (spec grouping):
 *   1. The read       — facts / can't-know / interpretations (with confidence)
 *   2. Analysis       — conversation quality, reciprocity, energy balance, authenticity
 *   3. Opportunities  — connection, playfulness, emotional depth
 *   4. What to do     — moves, example lines (+why), avoid
 *   5. Your next move — headline + do/avoid/say trio + encouragement
 */

import { SocialAdvice, Confidence, EffortLevel, DepthLevel } from "../api";

interface AdviceReportProps {
  advice: SocialAdvice;
}

function List({ items }: { items: string[] }) {
  return <ul>{items.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}

function ConfidenceChip({ level }: { level: Confidence }) {
  return <span className={`conf-chip ${level.toLowerCase()}`}>{level} confidence</span>;
}

const RECIPROCITY_META: Record<string, string> = {
  HIGH: "High reciprocity",
  UNCLEAR: "Unclear reciprocity",
  LOW: "Low reciprocity",
};

const DEPTH_LABEL: Record<DepthLevel, string> = {
  SUPERFICIAL: "Superficial",
  CASUAL: "Casual",
  PERSONAL: "Personal",
  EMOTIONALLY_CONNECTED: "Emotionally connected",
};

const DEPTH_ORDER: DepthLevel[] = ["SUPERFICIAL", "CASUAL", "PERSONAL", "EMOTIONALLY_CONNECTED"];
const EFFORT_FILL: Record<EffortLevel, number> = { LOW: 33, MODERATE: 66, HIGH: 100 };

function EffortMeter({ label, level }: { label: string; level: EffortLevel }) {
  return (
    <div className="effort-row">
      <span className="effort-label">{label}</span>
      <div className="effort-track"><span className={`effort-fill ${level.toLowerCase()}`} style={{ width: `${EFFORT_FILL[level]}%` }} /></div>
      <span className="effort-val">{level}</span>
    </div>
  );
}

export function AdviceReport({ advice }: AdviceReportProps) {
  const cq = advice.conversation_quality;
  const ed = advice.emotional_depth;
  const eb = advice.energy_balance;
  const rec = advice.reciprocity;
  const auth = advice.authenticity;
  const nm = advice.next_move;
  const depthIdx = DEPTH_ORDER.indexOf(ed?.current_level);

  return (
    <div className="advice-result">
      {/* ── 1. The read ── */}
      <div className="advice-group">
        <span className="advice-group-title">The read</span>
        <p className="advice-group-sub">Keeping facts, unknowns, and guesses separate — no mind-reading.</p>
        {advice.what_you_know.length > 0 && (
          <div className="advice-block fact">
            <span className="advice-label">What you know</span>
            <List items={advice.what_you_know} />
          </div>
        )}
        {advice.what_you_cant_know_yet.length > 0 && (
          <div className="advice-block unknown">
            <span className="advice-label">What you can't know yet</span>
            <List items={advice.what_you_cant_know_yet} />
          </div>
        )}
        {advice.possible_interpretations.length > 0 && (
          <div className="advice-block maybe">
            <span className="advice-label">Possible readings — not conclusions</span>
            <div className="interp-list">
              {advice.possible_interpretations.map((it, i) => (
                <div className="interp-item" key={i}>
                  <ConfidenceChip level={it.confidence} />
                  <p>{it.text}</p>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* ── 2. Analysis ── */}
      {(cq?.summary || rec?.note || eb?.assessment || auth?.assessment) && (
        <div className="advice-group">
          <span className="advice-group-title">Analysis</span>
          <div className="analysis-grid">
            {rec?.note && (
              <div className="analysis-card">
                <span className={`reciprocity-badge ${rec.level.toLowerCase()}`}>{RECIPROCITY_META[rec.level] || "Reciprocity"}</span>
                <p>{rec.note}</p>
                <ConfidenceChip level={rec.confidence} />
              </div>
            )}
            {cq?.summary && (
              <div className="analysis-card">
                <span className="analysis-name">Conversation quality</span>
                <p>{cq.summary}</p>
                {cq.strengths.length > 0 && (
                  <div className="mini-list up"><span>Working</span><List items={cq.strengths} /></div>
                )}
                {cq.improvements.length > 0 && (
                  <div className="mini-list down"><span>Improve</span><List items={cq.improvements} /></div>
                )}
              </div>
            )}
            {eb?.assessment && (
              <div className="analysis-card">
                <span className="analysis-name">Energy balance</span>
                <p>{eb.assessment}</p>
                <EffortMeter label="You" level={eb.user_effort} />
                <EffortMeter label="Them" level={eb.other_person_effort} />
              </div>
            )}
            {auth?.assessment && (
              <div className="analysis-card">
                <span className="analysis-name">Authenticity</span>
                <p>{auth.assessment}</p>
                {auth.suggestion && <p className="analysis-tip">{auth.suggestion}</p>}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ── 3. Opportunities ── */}
      {(advice.connection_opportunities.length > 0 || advice.playfulness_opportunities.length > 0 || ed?.assessment) && (
        <div className="advice-group">
          <span className="advice-group-title">Opportunities</span>
          {ed?.assessment && (
            <div className="advice-block">
              <span className="advice-label">Emotional depth</span>
              <div className="depth-scale">
                {DEPTH_ORDER.map((d, i) => (
                  <span key={d} className={`depth-step ${i <= depthIdx ? "on" : ""}`}>{DEPTH_LABEL[d]}</span>
                ))}
              </div>
              <p>{ed.assessment}</p>
              {ed.suggestion && <p className="analysis-tip">{ed.suggestion}</p>}
            </div>
          )}
          {advice.connection_opportunities.length > 0 && (
            <div className="advice-block">
              <span className="advice-label">Ways to connect</span>
              <List items={advice.connection_opportunities} />
            </div>
          )}
          {advice.playfulness_opportunities.length > 0 && (
            <div className="advice-block">
              <span className="advice-label">Room for playfulness</span>
              <List items={advice.playfulness_opportunities} />
            </div>
          )}
        </div>
      )}

      {/* ── 4. What to do ── */}
      <div className="advice-group">
        <span className="advice-group-title">What to do</span>
        {advice.whats_going_well.length > 0 && (
          <div className="advice-block">
            <span className="advice-label">What's going well</span>
            <List items={advice.whats_going_well} />
          </div>
        )}
        {advice.how_to_do.length > 0 && (
          <div className="advice-block">
            <span className="advice-label">Your moves</span>
            <List items={advice.how_to_do} />
          </div>
        )}
        {advice.things_to_say.length > 0 && (
          <div className="advice-block">
            <span className="advice-label">Things you could say</span>
            <div className="example-lines">
              {advice.things_to_say.map((ex, i) => (
                <div className="example-line" key={i}>
                  <p className="example-quote">"{ex.line}"</p>
                  {ex.why && <p className="example-why">{ex.why}</p>}
                </div>
              ))}
            </div>
          </div>
        )}
        {advice.avoid.length > 0 && (
          <div className="advice-block warn">
            <span className="advice-label">Avoid</span>
            <List items={advice.avoid} />
          </div>
        )}
      </div>

      {/* ── 5. Your next move ── */}
      {(nm?.action || nm?.one_thing_to_do || nm?.one_example) && (
        <div className="next-move-card">
          <span className="next-move-title">Your next move</span>
          {nm.action && <p className="next-move-action">{nm.action}</p>}
          <div className="next-move-trio">
            {nm.one_thing_to_do && (
              <div className="trio-item do"><span>Do</span><p>{nm.one_thing_to_do}</p></div>
            )}
            {nm.one_thing_to_avoid && (
              <div className="trio-item avoid"><span>Avoid</span><p>{nm.one_thing_to_avoid}</p></div>
            )}
            {nm.one_example && (
              <div className="trio-item example"><span>Say</span><p>"{nm.one_example}"</p></div>
            )}
          </div>
        </div>
      )}

      {advice.encouragement && <p className="advice-encourage">{advice.encouragement}</p>}
    </div>
  );
}
