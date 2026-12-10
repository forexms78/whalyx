"use client";

import { useEffect, useRef, useState } from "react";
import { PieChart, Pie, Cell, ResponsiveContainer, Tooltip } from "recharts";
import { useT } from "@/contexts/LanguageContext";

const API = process.env.NEXT_PUBLIC_API_URL;
const AUTH_KEY = "mylab_token";
const LOCK_EVENT = "mylab:lock";

// 모든 My Lab 읽기에 로그인 때 받은 출입증을 싣는다(비밀번호는 저장하지 않는다). 401(만료·무효)이면 저장값을 지우고 게이트로 돌린다.
function mylabFetch(path: string): Promise<Response> {
  const token = sessionStorage.getItem(AUTH_KEY) ?? "";
  return fetch(`${API}/mylab/${path}`, { headers: { "X-MyLab-Token": token } }).then(r => {
    if (r.status === 401) {
      sessionStorage.removeItem(AUTH_KEY);
      window.dispatchEvent(new Event(LOCK_EVENT));
      throw new Error("unauthorized");
    }
    return r;
  });
}

interface Holding {
  name: string;
  ticker: string;
  qty: number;
  avg_cost: number;
  current_price: number | null;
  value: number;
  pnl: number;
  pnl_pct: number;
  live: boolean;
}

interface Section {
  key: string;
  title: string;
  holdings: Holding[];
  total_value: number;
}

interface PortfolioData {
  updated_at: string;
  usd_krw: number;
  summary: {
    total_value: number;
    total_pnl: number;
    total_pnl_pct: number;
    holdings_count: number;
  };
  sections: Section[];
}

type SectionTab = "all" | "kr_stocks" | "kr_etf" | "us_stocks" | "us_etf";
type MainView = "portfolio" | "rebalance" | "history";

interface RebalanceAction {
  ticker: string;
  name: string;
  action: "sell" | "trim" | "buy" | "hold";
  weight_from: number;
  weight_to: number;
  reason: string;
}
interface RebalanceData {
  exists: boolean;
  date?: string;
  title?: string;
  filename?: string;
  current_allocation?: Record<string, number>;
  target_allocation?: Record<string, number>;
  actions?: RebalanceAction[];
}

interface SnapshotFile {
  name: string;
  path: string;
  title: string;
  sha: string;
  size: number;
}

interface SnapshotRow {
  name: string;
  ticker: string;
  qty: string;
  value: string;
  pnl: string;
  pnl_pct: string;
}

interface SnapshotSection {
  title: string;
  rows: SnapshotRow[];
}

interface ParsedSnapshot {
  date: string;
  sections: SnapshotSection[];
  changes: string[];
}

// ─── 유틸 ────────────────────────────────────────────────────────────────
function fmtKrw(v: number): string {
  if (Math.abs(v) >= 1_000_000) {
    return (v / 10_000).toFixed(0) + "만";
  }
  return v.toLocaleString("ko-KR");
}

function fmtFull(v: number): string {
  return v.toLocaleString("ko-KR");
}

function pnlColor(v: number): string {
  if (v > 0) return "var(--green)";
  if (v < 0) return "var(--red)";
  return "var(--text-muted)";
}


// ─── 비밀번호 게이트 ─────────────────────────────────────────────────────
function LockGate({ onUnlock }: { onUnlock: () => void }) {
  const { t } = useT();
  const [pw, setPw] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => { inputRef.current?.focus(); }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!pw.trim()) return;
    setLoading(true);
    setError("");
    try {
      const res = await fetch(`${API}/mylab/auth`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pw }),
      });
      const token = res.ok ? (await res.json()).token : null;
      if (token) {
        sessionStorage.setItem(AUTH_KEY, token);
        onUnlock();
      } else {
        setError(t(res.status === 429 ? "mylab.lock.tooMany" : "mylab.lock.wrong"));
        setPw("");
        inputRef.current?.focus();
      }
    } catch {
      setError(t("mylab.lock.wrong"));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", minHeight: 320, gap: 16 }}>
      <div style={{ width: 48, height: 48, borderRadius: "50%", background: "var(--accent-dim)", border: "1px solid var(--accent-glow)", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="var(--accent)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
          <path d="M7 11V7a5 5 0 0 1 10 0v4" />
        </svg>
      </div>
      <div style={{ textAlign: "center" }}>
        <div style={{ fontSize: 18, fontWeight: 800, color: "var(--text-primary)", marginBottom: 6 }}>{t("mylab.lock.title")}</div>
        <div style={{ fontSize: 13, color: "var(--text-muted)" }}>{t("mylab.lock.desc")}</div>
      </div>
      <form onSubmit={handleSubmit} style={{ display: "flex", gap: 8, flexDirection: "column", alignItems: "center", width: "100%", maxWidth: 320 }}>
        <input ref={inputRef} type="password" value={pw} onChange={e => setPw(e.target.value)} placeholder={t("mylab.lock.placeholder")}
          style={{ width: "100%", padding: "10px 14px", background: "var(--bg-2)", border: `1px solid ${error ? "var(--red)" : "var(--border)"}`, borderRadius: 8, fontSize: 14, color: "var(--text-primary)", outline: "none" }} />
        {error && <div style={{ fontSize: 12, color: "var(--red)", alignSelf: "flex-start" }}>{error}</div>}
        <button type="submit" disabled={loading || !pw.trim()}
          style={{ width: "100%", padding: "10px 0", background: "var(--accent)", color: "#fff", border: "none", borderRadius: 8, fontSize: 14, fontWeight: 700, cursor: loading ? "not-allowed" : "pointer", opacity: loading || !pw.trim() ? 0.6 : 1 }}>
          {loading ? "..." : t("mylab.lock.btn")}
        </button>
      </form>
    </div>
  );
}


// ─── KPI 카드 ────────────────────────────────────────────────────────────
function KpiCard({ label, value, sub, color }: { label: string; value: string; sub?: string; color?: string }) {
  return (
    <div style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: "18px 20px", flex: 1, minWidth: 160 }}>
      <div style={{ fontSize: 11, color: "var(--text-muted)", fontWeight: 600, letterSpacing: "0.04em", marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: 22, fontWeight: 800, color: color || "var(--text-primary)", letterSpacing: "-0.02em" }}>{value}</div>
      {sub && <div style={{ fontSize: 12, color: color || "var(--text-secondary)", marginTop: 4 }}>{sub}</div>}
    </div>
  );
}


// ─── 종목 행 ─────────────────────────────────────────────────────────────
function HoldingRow({ h, onTickerClick }: { h: Holding; onTickerClick?: (t: string) => void }) {
  const color = pnlColor(h.pnl);
  return (
    <div style={{
      display: "grid",
      gridTemplateColumns: "1.8fr 0.7fr 1.2fr 1.2fr 0.8fr",
      alignItems: "center",
      padding: "12px 16px",
      borderBottom: "1px solid var(--border)",
      fontSize: 13,
    }}>
      <div>
        <span style={{ fontWeight: 700, color: "var(--text-primary)" }}>{h.name}</span>
        {h.ticker && (
          <button
            onClick={() => onTickerClick?.(h.ticker)}
            style={{ marginLeft: 8, fontSize: 11, color: "var(--accent)", background: "none", border: "none", cursor: "pointer", fontFamily: "monospace" }}>
            {h.ticker}
          </button>
        )}
        {!h.live && <span style={{ marginLeft: 6, fontSize: 9, color: "var(--text-muted)", opacity: 0.6 }}>offline</span>}
      </div>
      <div style={{ color: "var(--text-secondary)", textAlign: "right" }}>{h.qty % 1 === 0 ? h.qty : h.qty.toFixed(4)}</div>
      <div style={{ fontWeight: 600, color: "var(--text-primary)", textAlign: "right" }}>{fmtFull(h.value)}</div>
      <div style={{ fontWeight: 600, color, textAlign: "right" }}>
        {h.pnl >= 0 ? "+" : ""}{fmtKrw(h.pnl)}
      </div>
      <div style={{
        fontWeight: 700, color, textAlign: "right",
        background: `${color}12`, borderRadius: 4, padding: "2px 6px",
        display: "inline-block", marginLeft: "auto",
      }}>
        {h.pnl_pct >= 0 ? "+" : ""}{h.pnl_pct.toFixed(1)}%
      </div>
    </div>
  );
}


// ─── 섹션 테이블 ─────────────────────────────────────────────────────────
function SectionTable({ section, onTickerClick }: { section: Section; onTickerClick?: (t: string) => void }) {
  return (
    <div style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, overflow: "hidden", marginBottom: 16 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "14px 16px", borderBottom: "1px solid var(--border)" }}>
        <span style={{ fontSize: 14, fontWeight: 700, color: "var(--text-primary)" }}>{section.title}</span>
        <span style={{ fontSize: 12, color: "var(--text-muted)" }}>{section.holdings.length}종목 / {fmtKrw(section.total_value)}원</span>
      </div>
      {/* 헤더 */}
      <div style={{
        display: "grid",
        gridTemplateColumns: "1.8fr 0.7fr 1.2fr 1.2fr 0.8fr",
        padding: "8px 16px",
        borderBottom: "1px solid var(--border)",
        fontSize: 11,
        color: "var(--text-muted)",
        fontWeight: 600,
        letterSpacing: "0.02em",
      }}>
        <div>종목</div>
        <div style={{ textAlign: "right" }}>수량</div>
        <div style={{ textAlign: "right" }}>평가금</div>
        <div style={{ textAlign: "right" }}>손익</div>
        <div style={{ textAlign: "right" }}>수익률</div>
      </div>
      {section.holdings.map((h, i) => (
        <HoldingRow key={`${h.name}-${i}`} h={h} onTickerClick={onTickerClick} />
      ))}
    </div>
  );
}


// ─── 배분 바 ─────────────────────────────────────────────────────────────
const SECTION_COLORS: Record<string, string> = {
  kr_stocks: "#3b82f6",
  kr_etf: "#8b5cf6",
  us_stocks: "#10b981",
  us_etf: "#f59e0b",
};

const SECTION_LABELS: Record<string, string> = {
  kr_stocks: "국내 주식",
  kr_etf: "국내 ETF",
  us_stocks: "해외 개별주",
  us_etf: "해외 ETF",
};

function AllocationBar({ sections, total }: { sections: Section[]; total: number }) {
  if (total === 0) return null;
  return (
    <div style={{ marginBottom: 24 }}>
      {/* 바 */}
      <div style={{ display: "flex", height: 10, borderRadius: 6, overflow: "hidden", marginBottom: 10 }}>
        {sections.map(s => (
          <div key={s.key} style={{ width: `${(s.total_value / total) * 100}%`, background: SECTION_COLORS[s.key] || "#666" }} />
        ))}
      </div>
      {/* 범례 */}
      <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
        {sections.map(s => {
          const pct = ((s.total_value / total) * 100).toFixed(1);
          return (
            <div key={s.key} style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
              <div style={{ width: 8, height: 8, borderRadius: 2, background: SECTION_COLORS[s.key] || "#666" }} />
              <span style={{ color: "var(--text-secondary)" }}>{SECTION_LABELS[s.key] || s.title}</span>
              <span style={{ fontWeight: 700, color: "var(--text-primary)" }}>{pct}%</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}


// ─── 스냅샷 파서 ─────────────────────────────────────────────────────────
function parseSnapshotMd(content: string): ParsedSnapshot {
  const lines = content.split("\n");
  let date = "";
  const sections: SnapshotSection[] = [];
  const changes: string[] = [];
  let currentSection: SnapshotSection | null = null;
  let inChanges = false;
  let inTable = false;
  let headerSkipped = false;

  for (const line of lines) {
    const trimmed = line.trim();

    const dateMatch = trimmed.match(/스냅샷.*(\d{4}-\d{2}-\d{2})/);
    if (dateMatch) { date = dateMatch[1]; continue; }

    if (trimmed.startsWith("## 변경")) { inChanges = true; inTable = false; continue; }

    if (inChanges) {
      if (trimmed.startsWith("- ")) changes.push(trimmed.slice(2));
      continue;
    }

    if (trimmed.startsWith("## ")) {
      currentSection = { title: trimmed.slice(3), rows: [] };
      sections.push(currentSection);
      inTable = false;
      headerSkipped = false;
      continue;
    }

    if (!currentSection || !trimmed.startsWith("|")) continue;
    if (/^\|[\s\-:]+\|/.test(trimmed)) { inTable = true; continue; }
    if (!headerSkipped && trimmed.includes("종목")) { headerSkipped = true; continue; }
    if (!inTable) { inTable = true; continue; }

    const cells = trimmed.split("|").slice(1, -1).map(c => c.trim());
    if (cells.length >= 6) {
      currentSection.rows.push({
        name: cells[0], ticker: cells[1], qty: cells[2],
        value: cells[3], pnl: cells[4], pnl_pct: cells[5],
      });
    }
  }
  return { date, sections, changes };
}


// ─── 스냅샷 히스토리 뷰 ─────────────────────────────────────────────────
function SnapshotHistoryView() {
  const [snapshots, setSnapshots] = useState<SnapshotFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState<ParsedSnapshot | null>(null);
  const [loadingContent, setLoadingContent] = useState(false);

  useEffect(() => {
    mylabFetch("snapshots")
      .then(r => r.json())
      .then(d => setSnapshots(d.files || []))
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);

  function handleSelect(file: SnapshotFile) {
    setLoadingContent(true);
    mylabFetch(`snapshots/${encodeURIComponent(file.name)}`)
      .then(r => r.json())
      .then(d => {
        const parsed = parseSnapshotMd(d.content || "");
        if (!parsed.date) parsed.date = file.name.replace(".md", "");
        setSelected(parsed);
      })
      .catch(() => {})
      .finally(() => setLoadingContent(false));
  }

  if (loading) return <div style={{ padding: "40px 0", textAlign: "center", color: "var(--text-muted)" }}>...</div>;

  if (!snapshots.length) return (
    <div style={{ padding: "60px 0", textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>
      기록된 스냅샷이 없습니다
    </div>
  );

  return (
    <div>
      {/* 날짜 선택 */}
      <div style={{ display: "flex", gap: 6, marginBottom: 20, overflowX: "auto", paddingBottom: 4 }}>
        {snapshots.map(f => {
          const d = f.name.replace(".md", "");
          const isActive = selected?.date === d;
          return (
            <button
              key={f.name}
              onClick={() => handleSelect(f)}
              style={{
                padding: "8px 16px", borderRadius: 8, fontSize: 13, fontWeight: isActive ? 700 : 400,
                background: isActive ? "var(--accent-dim)" : "var(--card)",
                border: isActive ? "1px solid var(--accent-glow)" : "1px solid var(--border)",
                color: isActive ? "var(--accent)" : "var(--text-secondary)",
                cursor: "pointer", whiteSpace: "nowrap", transition: "all 0.12s",
              }}
            >
              {d}
            </button>
          );
        })}
      </div>

      {loadingContent && <div style={{ padding: "40px 0", textAlign: "center", color: "var(--text-muted)" }}>...</div>}

      {/* 스냅샷 내용 */}
      {selected && !loadingContent && (
        <div className="fade-in">
          {/* 변경 사항 */}
          {selected.changes.length > 0 && (
            <div style={{
              background: "var(--card)", border: "1px solid var(--border)",
              borderRadius: 12, padding: 16, marginBottom: 16,
            }}>
              <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 10, color: "var(--text-primary)" }}>
                변경 사항
              </div>
              {selected.changes.map((c, i) => (
                <div key={i} style={{
                  fontSize: 12, color: "var(--text-secondary)", padding: "3px 0",
                  borderLeft: "2px solid var(--accent-glow)", paddingLeft: 10, marginBottom: 4,
                }}>
                  {c}
                </div>
              ))}
            </div>
          )}

          {/* 각 섹션 테이블 */}
          {selected.sections.map((sec, si) => (
            <div key={si} style={{
              background: "var(--card)", border: "1px solid var(--border)",
              borderRadius: 12, overflow: "hidden", marginBottom: 16,
            }}>
              <div style={{
                padding: "14px 16px", borderBottom: "1px solid var(--border)",
                display: "flex", justifyContent: "space-between", alignItems: "center",
              }}>
                <span style={{ fontSize: 14, fontWeight: 700, color: "var(--text-primary)" }}>{sec.title}</span>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>{sec.rows.length}종목</span>
              </div>
              {/* 헤더 */}
              <div style={{
                display: "grid", gridTemplateColumns: "1.8fr 0.7fr 1.2fr 1.2fr 0.8fr",
                padding: "8px 16px", borderBottom: "1px solid var(--border)",
                fontSize: 11, color: "var(--text-muted)", fontWeight: 600,
              }}>
                <div>종목</div>
                <div style={{ textAlign: "right" }}>수량</div>
                <div style={{ textAlign: "right" }}>평가금</div>
                <div style={{ textAlign: "right" }}>손익</div>
                <div style={{ textAlign: "right" }}>수익률</div>
              </div>
              {sec.rows.map((r, ri) => {
                const pnlVal = parseFloat(r.pnl.replace(/[^-\d.]/g, "") || "0");
                const color = pnlVal > 0 ? "var(--green)" : pnlVal < 0 ? "var(--red)" : "var(--text-muted)";
                return (
                  <div key={ri} style={{
                    display: "grid", gridTemplateColumns: "1.8fr 0.7fr 1.2fr 1.2fr 0.8fr",
                    alignItems: "center", padding: "12px 16px",
                    borderBottom: ri < sec.rows.length - 1 ? "1px solid var(--border)" : "none",
                    fontSize: 13,
                  }}>
                    <div>
                      <span style={{ fontWeight: 700 }}>{r.name}</span>
                      <span style={{ marginLeft: 6, fontSize: 11, color: "var(--accent)", fontFamily: "monospace" }}>{r.ticker}</span>
                    </div>
                    <div style={{ textAlign: "right", color: "var(--text-secondary)" }}>{r.qty}</div>
                    <div style={{ textAlign: "right", fontWeight: 600 }}>{r.value}</div>
                    <div style={{ textAlign: "right", fontWeight: 600, color }}>{r.pnl}</div>
                    <div style={{
                      textAlign: "right", fontWeight: 700, color,
                      background: `${color}12`, borderRadius: 4, padding: "2px 6px",
                      display: "inline-block", marginLeft: "auto",
                    }}>{r.pnl_pct}</div>
                  </div>
                );
              })}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}


// ─── 리밸런싱: 테마 비중 바 ─────────────────────────────────────────────
const THEME_COLORS: Record<string, string> = {
  "테크": "#10b981", "우주": "#f59e0b", "금": "#eab308", "방어": "#3b82f6", "기타": "#6b7280",
};

function ThemeAllocationBar({ current, target }: { current: Record<string, number>; target: Record<string, number> }) {
  const themes = Array.from(new Set([...Object.keys(current), ...Object.keys(target)]));
  return (
    <div style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16, marginBottom: 16 }}>
      <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 12, color: "var(--text-primary)" }}>테마 비중 변화 (적용 전 → 후)</div>
      {themes.map(th => {
        const from = current[th] ?? 0, to = target[th] ?? 0;
        const arrow = to > from ? "↑" : to < from ? "↓" : "=";
        const col = THEME_COLORS[th] || "#6b7280";
        return (
          <div key={th} style={{ display: "grid", gridTemplateColumns: "60px 1fr 110px", alignItems: "center", gap: 8, marginBottom: 8, fontSize: 12 }}>
            <span style={{ color: "var(--text-secondary)", fontWeight: 600 }}>{th}</span>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <div style={{ height: 8, width: `${from}%`, background: `${col}66`, borderRadius: 4 }} />
              <span style={{ color: "var(--text-muted)" }}>→</span>
              <div style={{ height: 8, width: `${to}%`, background: col, borderRadius: 4 }} />
            </div>
            <span style={{ textAlign: "right", color: "var(--text-secondary)" }}>{from}% → {to}% {arrow}</span>
          </div>
        );
      })}
    </div>
  );
}


// ─── 리밸런싱: 종목 액션 오버레이 ───────────────────────────────────────
const ACTION_LABEL: Record<string, string> = { sell: "전량매도", trim: "일부매도", buy: "신규매수", hold: "유지" };

function ActionList({ actions, portfolio }: { actions: RebalanceAction[]; portfolio: PortfolioData }) {
  const held = portfolio.sections.flatMap(s => s.holdings);
  const sellTrim = actions.filter(a => a.action === "sell" || a.action === "trim");
  const buys = actions.filter(a => a.action === "buy");

  return (
    <div style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, overflow: "hidden", marginBottom: 16 }}>
      <div style={{ padding: "14px 16px", borderBottom: "1px solid var(--border)", fontSize: 14, fontWeight: 700, color: "var(--text-primary)" }}>종목별 액션</div>
      {held.map((h, i) => {
        const act = sellTrim.find(a => a.ticker === h.ticker);
        const hatch = act
          ? { backgroundImage: "repeating-linear-gradient(45deg, transparent, transparent 6px, color-mix(in srgb, var(--red) 18%, transparent) 6px, color-mix(in srgb, var(--red) 18%, transparent) 7px)" }
          : {};
        return (
          <div key={`${h.ticker}-${i}`} style={{ display: "grid", gridTemplateColumns: "1.6fr 0.7fr 1.2fr 1.4fr", alignItems: "center", padding: "12px 16px", borderBottom: "1px solid var(--border)", fontSize: 13, ...hatch }}>
            <div><span style={{ fontWeight: 700 }}>{h.name}</span> <span style={{ fontSize: 11, color: "var(--accent)", fontFamily: "monospace" }}>{h.ticker}</span></div>
            <div style={{ textAlign: "right", color: "var(--text-secondary)" }}>{h.qty % 1 === 0 ? h.qty : h.qty.toFixed(2)}</div>
            <div style={{ textAlign: "right", fontWeight: 600 }}>{fmtFull(h.value)}</div>
            <div style={{ textAlign: "right", fontWeight: 700, color: act ? "var(--red)" : "var(--text-muted)" }}>
              {act ? `${ACTION_LABEL[act.action]} ${act.weight_from}%→${act.weight_to}%` : "유지"}
            </div>
          </div>
        );
      })}
      {buys.map((a, i) => (
        <div key={`buy-${i}`} style={{ display: "grid", gridTemplateColumns: "1.6fr 0.7fr 1.2fr 1.4fr", alignItems: "center", padding: "12px 16px", fontSize: 13, border: "1px solid var(--green)", borderRadius: 8, margin: "6px 8px", background: "color-mix(in srgb, var(--green) 7%, transparent)" }}>
          <div><span style={{ fontWeight: 700 }}>{a.name}</span> <span style={{ fontSize: 11, color: "var(--green)", fontFamily: "monospace" }}>{a.ticker}</span> <span style={{ fontSize: 10, color: "var(--green)", fontWeight: 700, marginLeft: 4 }}>신규</span></div>
          <div />
          <div style={{ textAlign: "right", color: "var(--text-muted)", fontSize: 11 }}>목표 {a.weight_to}%</div>
          <div style={{ textAlign: "right", fontWeight: 700, color: "var(--green)" }}>신규매수</div>
        </div>
      ))}
    </div>
  );
}


// ─── 리밸런싱: 보유종목 도넛 ─────────────────────────────────────────────
const DONUT_COLORS = ["#10b981", "#f59e0b", "#3b82f6", "#8b5cf6", "#eab308", "#ef4444", "#06b6d4", "#ec4899", "#6b7280"];

function HoldingDonut({ portfolio }: { portfolio: PortfolioData }) {
  const held = [...portfolio.sections.flatMap(s => s.holdings)].sort((a, b) => b.value - a.value);
  const top = held.slice(0, 8).map(h => ({ name: h.name, value: h.value }));
  const restVal = held.slice(8).reduce((s, h) => s + h.value, 0);
  const data = restVal > 0 ? [...top, { name: "기타", value: restVal }] : top;
  return (
    <div style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
      <div style={{ fontSize: 14, fontWeight: 700, marginBottom: 12, color: "var(--text-primary)" }}>보유종목 비중</div>
      <ResponsiveContainer width="100%" height={260}>
        <PieChart>
          <Pie data={data} dataKey="value" nameKey="name" cx="50%" cy="50%" innerRadius={60} outerRadius={100} paddingAngle={2}>
            {data.map((_, i) => <Cell key={i} fill={DONUT_COLORS[i % DONUT_COLORS.length]} />)}
          </Pie>
          <Tooltip formatter={(v) => `${fmtKrw(Number(v))}원`} />
        </PieChart>
      </ResponsiveContainer>
    </div>
  );
}


// ─── 리밸런싱: 적용 뷰 ───────────────────────────────────────────────────
function RebalanceView({ portfolio }: { portfolio: PortfolioData }) {
  const [reb, setReb] = useState<RebalanceData | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    mylabFetch("rebalance").then(r => r.json()).then(setReb).catch(() => setReb({ exists: false })).finally(() => setLoading(false));
  }, []);
  if (loading) return <div style={{ padding: "40px 0", textAlign: "center", color: "var(--text-muted)" }}>...</div>;
  if (!reb?.exists) return <div style={{ padding: "60px 0", textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>아직 6번모드 분석이 없습니다</div>;
  return (
    <div className="fade-in">
      <div style={{ marginBottom: 16 }}>
        <span style={{ fontSize: 15, fontWeight: 800, color: "var(--text-primary)" }}>{reb.title}</span>
        <span style={{ marginLeft: 10, fontSize: 12, color: "var(--text-muted)" }}>{reb.date} 기준</span>
      </div>
      {reb.current_allocation && reb.target_allocation && (
        <ThemeAllocationBar current={reb.current_allocation} target={reb.target_allocation} />
      )}
      <ActionList actions={reb.actions || []} portfolio={portfolio} />
      <HoldingDonut portfolio={portfolio} />
    </div>
  );
}


// ─── 메인 컴포넌트 ───────────────────────────────────────────────────────
export default function MyLabSection() {
  const { t } = useT();
  const [unlocked, setUnlocked] = useState(false);
  const [portfolio, setPortfolio] = useState<PortfolioData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [activeTab, setActiveTab] = useState<SectionTab>("all");
  const [mainView, setMainView] = useState<MainView>("portfolio");

  useEffect(() => {
    sessionStorage.removeItem("mylab_pw");  // 이전 판이 평문으로 남긴 비밀번호 정리
    if (sessionStorage.getItem(AUTH_KEY)) setUnlocked(true);
    const lock = () => { setUnlocked(false); setPortfolio(null); };
    window.addEventListener(LOCK_EVENT, lock);
    return () => window.removeEventListener(LOCK_EVENT, lock);
  }, []);

  useEffect(() => {
    if (!unlocked) return;
    setLoading(true);
    setError(false);
    mylabFetch("portfolio")
      .then(r => { if (!r.ok) throw new Error(); return r.json(); })
      .then(setPortfolio)
      .catch(() => setError(true))
      .finally(() => setLoading(false));
  }, [unlocked]);

  if (!unlocked) return <div className="fade-in"><LockGate onUnlock={() => setUnlocked(true)} /></div>;

  if (loading) return (
    <div className="fade-in" style={{ padding: "60px 0", textAlign: "center", color: "var(--text-muted)" }}>
      {t("mylab.loading")}
    </div>
  );

  if (error || !portfolio) return (
    <div className="fade-in" style={{ padding: "60px 0", textAlign: "center", color: "var(--red)" }}>
      {t("mylab.error")}
    </div>
  );

  const { summary, sections } = portfolio;
  const pnlSign = summary.total_pnl >= 0 ? "+" : "";
  const pnlColor_ = pnlColor(summary.total_pnl);

  const tabs: { id: SectionTab; label: string }[] = [
    { id: "all", label: "전체" },
    { id: "us_stocks", label: "해외 개별주" },
    { id: "us_etf", label: "해외 ETF" },
    { id: "kr_stocks", label: "국내 주식" },
    { id: "kr_etf", label: "국내 ETF" },
  ];

  const visibleSections = activeTab === "all"
    ? sections
    : sections.filter(s => s.key === activeTab);

  const krCount = sections.filter(s => s.key.startsWith("kr_")).reduce((a, s) => a + s.holdings.length, 0);
  const usCount = summary.holdings_count - krCount;

  return (
    <div className="fade-in">
      {/* 헤더 + 뷰 전환 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 20 }}>
        <div>
          <h2 style={{ fontSize: 22, fontWeight: 800, color: "var(--text-primary)", margin: 0 }}>My Portfolio</h2>
          <p style={{ fontSize: 12, color: "var(--text-muted)", margin: "4px 0 0" }}>
            실시간 / {summary.holdings_count}종목 / USD {portfolio.usd_krw.toLocaleString("ko-KR")}원
          </p>
        </div>
        <div style={{ display: "flex", gap: 4 }}>
          {([["portfolio", "현재"], ["rebalance", "적용"], ["history", "히스토리"]] as [MainView, string][]).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setMainView(id)}
              style={{
                padding: "6px 14px", borderRadius: 8, fontSize: 12, fontWeight: mainView === id ? 700 : 400,
                background: mainView === id ? "var(--accent-dim)" : "transparent",
                border: mainView === id ? "1px solid var(--accent-glow)" : "1px solid var(--border)",
                color: mainView === id ? "var(--accent)" : "var(--text-secondary)",
                cursor: "pointer",
              }}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {mainView === "history" ? (
        <SnapshotHistoryView />
      ) : mainView === "rebalance" ? (
        <RebalanceView portfolio={portfolio} />
      ) : (
        <>
          {/* KPI */}
          <div style={{ display: "flex", gap: 12, marginBottom: 24, flexWrap: "wrap" }}>
            <KpiCard label="총 평가금" value={`${fmtKrw(summary.total_value)}원`} />
            <KpiCard
              label="총 손익"
              value={`${pnlSign}${fmtKrw(summary.total_pnl)}원`}
              sub={`${pnlSign}${summary.total_pnl_pct.toFixed(1)}%`}
              color={pnlColor_}
            />
            <KpiCard label="종목 수" value={`${summary.holdings_count}`} sub={`국내 ${krCount} / 해외 ${usCount}`} />
          </div>

          {/* 배분 바 */}
          <AllocationBar sections={sections} total={summary.total_value} />

          {/* 탭 */}
          <div style={{ display: "flex", gap: 4, marginBottom: 16, overflowX: "auto" }}>
            {tabs.map(tab => (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                style={{
                  background: activeTab === tab.id ? "var(--accent-dim)" : "transparent",
                  border: activeTab === tab.id ? "1px solid var(--accent-glow)" : "1px solid transparent",
                  borderRadius: 8, padding: "6px 14px",
                  color: activeTab === tab.id ? "var(--accent)" : "var(--text-secondary)",
                  cursor: "pointer", fontSize: 13, fontWeight: activeTab === tab.id ? 600 : 400,
                  whiteSpace: "nowrap",
                }}>
                {tab.label}
              </button>
            ))}
          </div>

          {/* 종목 테이블 */}
          {visibleSections.map(s => (
            <SectionTable key={s.key} section={s} />
          ))}
        </>
      )}
    </div>
  );
}
