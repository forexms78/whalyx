"use client";

import { useEffect, useRef, useState } from "react";
import { useT } from "@/contexts/LanguageContext";

const API = process.env.NEXT_PUBLIC_API_URL;

type H = "1d" | "7d" | "30d";
const HS: H[] = ["1d", "7d", "30d"];

type Case = {
  id: number; ticker: string; pick_type: "buy" | "sell"; snapshot_date: string;
  horizon: H; ret: number; spy_ret: number; hit: boolean; hit_vs_spy: boolean;
};
type HStat = {
  graded: number; hit_rate: number | null; vs_spy_graded: number; hit_vs_spy_rate: number | null;
  split_case: Case | null; split_case_opposite: Case | null;
};
type Summary = { total_predictions: number; horizons: Record<H, HStat> | null; error?: string };
type Failure = { horizon: H; root_cause: string; avoid_rule: string };
type Snap = {
  id: number; ticker: string; pick_type: "buy" | "sell" | "watch"; snapshot_date: string;
  ret_1d: number | null; ret_7d: number | null; ret_30d: number | null;
  hit_1d: boolean | null; hit_7d: boolean | null; hit_30d: boolean | null;
  failures?: Failure[];
};
type Week = { week_start: string; hit_rate_7d: number | null; total_7d: number };
type Rule = { category: string; count: number; avoid_rule: string; injected: boolean; penalized: boolean };

// 회고 주소 하나 — 오류는 HTTP 실패와 몸통의 error 필드 둘 다. 다시 시도는 이 주소만 다시 부른다. path 가 null 이면 아직 부르지 않는다.
function useReview<T extends { error?: string }>(path: string | null) {
  const [s, setS] = useState<{ data: T | null; loading: boolean; error: boolean }>({ data: null, loading: true, error: false });
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    fetch(`${API}${path}`)
      .then(r => { if (!r.ok) throw new Error(r.statusText); return r.json(); })
      .then((d: T) => { if (alive) setS({ data: d, loading: false, error: !!d.error }); })
      .catch(() => { if (alive) setS({ data: null, loading: false, error: true }); });
    return () => { alive = false; };
  }, [path, n]);
  const retry = () => { setS({ data: null, loading: true, error: false }); setN(x => x + 1); };
  return { ...s, retry };
}

const pct = (v: number | null | undefined) => v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;
const tone = (v: number | null | undefined) => v == null ? "var(--fg-subtle)" : v >= 0 ? "var(--up)" : "var(--down)";
const mmdd = (d: string) => `${d.slice(5, 7)}/${d.slice(8, 10)}`;
// 영문 티커를 한국어로 읽을 때 받침 유무 — L·M·N·R 과 숫자 0·1·3·6·7·8 은 받침으로 끝난다
const topic = (tk: string) => /[LMNR013678]$/i.test(tk) ? "은" : "는";
// 적중률 → '10번 중 몇 번' — 0%·100% 가 아니면 1~9 로 묶는다(95% 가 '10번 중 10번'이 되지 않게)
const of10 = (rate: number) => rate > 0 && rate < 100 ? Math.min(9, Math.max(1, Math.round(rate / 10))) : Math.round(rate / 10);
type SnapRes = { items: Snap[]; error?: string };

export default function ReviewSection() {
  const { t, lang } = useT();
  const f = (key: string, v: Record<string, string | number>) =>
    t(key).replace(/\{(\w+)\}/g, (_, k) => String(v[k] ?? ""));
  const [h, setH] = useState<H>("7d");
  const [open, setOpen] = useState<number | null>(null);
  // 최근 채점 목록은 기간마다 서버에서 그 기간에 채점된 행만 받는다 — 한 번 연 기간은 받은 결과를 다시 쓴다
  const [seen, setSeen] = useState<Record<H, boolean>>({ "1d": false, "7d": true, "30d": false });
  const snapPath = (k: H) => seen[k] ? `/review/snapshots?horizon=${k}&limit=8` : null;
  const snapsBy = {
    "1d": useReview<SnapRes>(snapPath("1d")),
    "7d": useReview<SnapRes>(snapPath("7d")),
    "30d": useReview<SnapRes>(snapPath("30d")),
  };
  const snaps = snapsBy[h];
  // 다시 불러오기를 누르면 단추가 자리 표시로 바뀌어 사라진다 — 포커스를 카드 바깥(이 묶음)으로 옮긴다
  const rootRef = useRef<HTMLDivElement>(null);

  const sum = useReview<Summary>("/review/summary");
  const weeks = useReview<{ items: Week[]; error?: string }>("/review/weekly-trend");
  const lessons = useReview<{ rules?: Rule[]; error?: string }>("/review/lessons");

  const period = t(`review.period.${h}`);
  const kindLabel = (k: string) => t(`review.kind.${k}`);
  const hz = sum.data?.horizons ?? null;
  const st = hz?.[h] ?? null;
  const nothingGraded = !sum.loading && !sum.error && (!hz || HS.every(k => !hz[k]?.graded));

  const allFailed = sum.error && snaps.error && weeks.error && lessons.error;
  const errorCard = (what: string, retry: () => void) => (
    <div key={what} className="card" role="alert">
      <h2 id={`rv-err-${what}`}>{t(`review.error.${what}`)}</h2>
      <p className="sub">{t("review.error.sub")}</p>
      <button className="text-btn" aria-describedby={`rv-err-${what}`}
        onClick={() => { rootRef.current?.focus(); retry(); }}>{t("review.retry")}</button>
    </div>
  );
  const skeleton = (key: string) => (
    <div key={key} className="card" role="status" aria-label={t("review.loading")}>
      <div className="skeleton" style={{ width: 90, height: 56 }} />
      <div className="skeleton" style={{ width: "85%", height: 20, marginTop: 16 }} />
      <div className="skeleton" style={{ width: "60%", height: 16, marginTop: 10 }} />
    </div>
  );

  // ① ② ③ 기간 전환 + 큰 적중률 + 두 막대
  const top = () => {
    if (sum.loading) return skeleton("top");
    if (sum.error) return errorCard("summary", sum.retry);
    if (nothingGraded) return (
      <div className="card">
        <h2>{t("review.empty.title")}</h2>
        <p className="sub">
          {sum.data?.total_predictions ? f("review.empty.sub", { n: sum.data.total_predictions }) : t("review.empty.none")}
        </p>
      </div>
    );
    const vs = st?.hit_vs_spy_rate ?? null;
    return (
      <div className="card">
        <div className="seg" role="group" aria-label={t("review.horizon")}>
          {HS.map(k => (
            <button key={k} aria-pressed={h === k} onClick={() => { setH(k); setOpen(null); setSeen(v => ({ ...v, [k]: true })); }}>
              {t(`review.seg.${k}`)}
            </button>
          ))}
        </div>
        {!st?.graded || st.hit_rate == null ? (
          <p className="line1">{f("review.noHorizon", { p: period })}</p>
        ) : (
          <>
            <div className="big num">{Math.round(st.hit_rate)}<small>%</small></div>
            <p className="line1">{f("review.line1", { n: of10(st.hit_rate) })}</p>
            {vs != null && <p className="line2">{f("review.line2", { n: of10(vs) })}</p>}
            <div className="bars">
              <div className="bar">
                <span>{t("review.bar.abs")}</span>
                <div className="t"><i style={{ width: `${st.hit_rate}%`, background: "var(--accent)" }} /></div>
                <b className="num">{Math.round(st.hit_rate)}%</b>
              </div>
              {vs != null && (
                <div className="bar">
                  <span>{t("review.bar.vs")}</span>
                  <div className="t"><i style={{ width: `${vs}%`, background: "var(--fg-subtle)" }} /></div>
                  <b className="num">{Math.round(vs)}%</b>
                </div>
              )}
            </div>
            <p className="fine">
              {vs != null
                ? f("review.fine.spy", { n: st.graded, m: st.vs_spy_graded })
                : f("review.fine", { n: st.graded })}
            </p>
          </>
        )}
      </div>
    );
  };

  // ④ 두 기준이 갈린 사례 — 선택한 기간의 사례, 없으면 카드 숨김
  const split = () => {
    const c = st?.split_case;
    if (!c) return null;
    // 오름·내림·그대로(0) — 그대로면 buy·sell 모두 빗나감이라 시장 쪽 숫자로 설명한다
    const dir = (v: number) => v > 0 ? "Up" : v < 0 ? "Down" : "Flat";
    const o = st?.split_case_opposite;
    const max = Math.max(Math.abs(c.ret), Math.abs(c.spy_ret)) || 1;
    return (
      <div className="card">
        <h2>{t("review.split.title")}</h2>
        <p className="sub">
          {f(`review.split.${dir(c.ret).toLowerCase()}`, { tk: c.ticker, ec: topic(c.ticker), p: period, spy: pct(c.spy_ret) })}
        </p>
        <div className="bars">
          <div className="bar">
            <span>{c.ticker} {kindLabel(c.pick_type)}</span>
            <div className="t"><i style={{ width: `${Math.abs(c.ret) / max * 80}%`, background: tone(c.ret) }} /></div>
            <b className="num" style={{ color: tone(c.ret) }}>{pct(c.ret)}</b>
          </div>
          <div className="bar">
            <span>{t("review.split.spy")}</span>
            <div className="t"><i style={{ width: `${Math.abs(c.spy_ret) / max * 80}%`, background: "var(--fg-subtle)" }} /></div>
            <b className="num">{pct(c.spy_ret)}</b>
          </div>
        </div>
        <div className="vs">
          <div>
            <p>{t(c.pick_type === "buy" ? "review.split.absBuy" : "review.split.absSell")}</p>
            <strong style={{ color: c.hit ? "var(--up)" : "var(--down)" }}>{t(c.hit ? "review.hit" : "review.miss")}</strong>
          </div>
          <div>
            <p>{t("review.split.vsLabel")}</p>
            <strong style={{ color: c.hit_vs_spy ? "var(--up)" : "var(--down)" }}>{t(c.hit_vs_spy ? "review.hit" : "review.miss")}</strong>
          </div>
        </div>
        {o && (
          <p className="fine">
            {f(`review.split.opp${dir(o.ret)}`, {
              // 영어 문장 중간에선 소문자(buy·sell) — 한국어는 그대로
              tk: o.ticker, k: kindLabel(o.pick_type).toLowerCase(), r: Math.abs(o.ret).toFixed(1),
              res: t(o.hit ? "review.opp.hit" : "review.opp.miss"), spy: pct(o.spy_ret),
            })}
          </p>
        )}
      </div>
    );
  };

  // ⑤ 주별 7일 적중률 — 채점된 주가 2주 미만이면 숨김
  const trend = () => {
    if (weeks.loading) return skeleton("trend");
    if (weeks.error) return errorCard("trend", weeks.retry);
    const pts = (weeks.data?.items ?? []).filter(w => w.total_7d > 0 && w.hit_rate_7d != null);
    if (pts.length < 2) return null;
    const a = Math.round(pts[0].hit_rate_7d!), b = Math.round(pts[pts.length - 1].hit_rate_7d!);
    const dir = b > a ? "up" : b < a ? "down" : "flat";
    return (
      <div className="card">
        <h2>{f(`review.trend.${dir}`, { a, b })}</h2>
        <p className="sub">
          {f("review.trend.sub", { n: pts.length })}
          {pts.some(w => w.total_7d < 20) && ` ${t("review.trend.small")}`}
        </p>
        <WeekChart pts={pts} label={f("review.trend.aria", {
          v: pts.map(w => `${mmdd(w.week_start)} ${Math.round(w.hit_rate_7d!)}%`).join(", "),
        })} hitWord={t("review.trend.hitWord")} />
      </div>
    );
  };

  // ⑥ 규칙 — 주입 중이 아니면 제목·설명을 사실대로 바꾼다
  const rules = () => {
    if (lessons.loading) return skeleton("rules");
    if (lessons.error) return errorCard("rules", lessons.retry);
    const rs = lessons.data?.rules ?? [];
    if (!rs.length) return (
      <div className="card">
        <h2>{t("review.rules.titleOff")}</h2>
        <p className="sub">{t("review.rules.empty")}</p>
      </div>
    );
    const on = rs.some(r => r.injected);
    return (
      <div className="card">
        <h2>{t(on ? "review.rules.title" : "review.rules.titleOff")}</h2>
        <p className="sub">{on ? f("review.rules.sub", { n: t(`review.count.${rs.length}`) }) : t("review.rules.subOff")}</p>
        <ol className="rules">
          {rs.map(r => (
            <li key={r.category}>
              <p>{r.avoid_rule}</p>
              <span>
                {f(r.count === 1 ? "review.rules.born1" : "review.rules.born", { n: r.count })}
                {on && ` · ${t(r.penalized ? "review.rules.penalty" : "review.rules.ref")}`}
              </span>
            </li>
          ))}
        </ol>
      </div>
    );
  };

  // ⑦ 최근 채점된 추천 — 선택한 기간에 채점된 최신 8건(서버가 거른다), 빗나간 것은 눌러서 이유
  const list = () => {
    if (snaps.loading) return skeleton(`list-${h}`);
    if (snaps.error) return errorCard("list", snaps.retry);
    const rows = (snaps.data?.items ?? []).filter(s => s[`hit_${h}` as const] != null).slice(0, 8);
    return (
      <div className="card">
        <h2>{t("review.list.title")}</h2>
        <p className="sub">{rows.length ? t("review.list.sub") : f("review.list.empty", { p: period })}</p>
        {rows.length > 0 && (
          <div className="list">
            {rows.map(s => {
              const ret = s[`ret_${h}` as const], hit = s[`hit_${h}` as const];
              const say = s.pick_type === "watch"
                ? t(hit ? "review.watch.hit" : "review.watch.miss")
                : t(hit ? "review.hit" : "review.miss");
              const body = (
                <>
                  <span className="l">
                    <span className="tk">{s.ticker}</span>
                    <span className="meta">{f("review.list.meta", { k: kindLabel(s.pick_type), d: mmdd(s.snapshot_date), p: period })}</span>
                  </span>
                  <span className="r">
                    <b className="num" style={{ color: tone(ret) }}>{pct(ret)}</b>
                    <span className="say">{say}</span>
                  </span>
                </>
              );
              if (hit) return <div key={s.id} className="row">{body}</div>;
              const fa = s.failures?.find(x => x.horizon === h);
              const isOpen = open === s.id;
              return (
                <div key={s.id}>
                  <button className="row btn" aria-expanded={isOpen} aria-controls={isOpen ? `why-${s.id}` : undefined}
                    onClick={() => setOpen(isOpen ? null : s.id)}>
                    {body}
                    <svg className={isOpen ? "chev on" : "chev"} width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
                      <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </button>
                  {isOpen && (
                    <div className="why" id={`why-${s.id}`}>
                      {fa ? (
                        <>
                          <p><b>{t("review.why")}</b>{fa.root_cause}</p>
                          <p><b>{t("review.changed")}</b>{fa.avoid_rule}</p>
                        </>
                      ) : <p>{t("review.why.none")}</p>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="rv fade-in" lang={lang} ref={rootRef} tabIndex={-1}>
      {allFailed ? (
        <div className="card" role="alert">
          <h2 id="rv-err-all">{t("review.error.title")}</h2>
          <p className="sub">{t("review.error.sub")}</p>
          <button className="text-btn" aria-describedby="rv-err-all" onClick={() => {
            rootRef.current?.focus();
            sum.retry(); snaps.retry(); weeks.retry(); lessons.retry();
          }}>{t("review.retry")}</button>
        </div>
      ) : top()}
      {!nothingGraded && !allFailed && (
        <>
          {split()}
          {trend()}
          {rules()}
          {list()}
        </>
      )}

      <style jsx>{`
        .rv:focus-visible { box-shadow: none; }   /* 다시 불러오기 뒤 포커스 자리일 뿐 — 묶음 전체에 링을 그리지 않는다 */
        .rv { --rv-sunken: var(--surface-hover); --rv-pressed: var(--surface-hover); max-width: 720px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; word-break: keep-all; }
        :global([data-theme="light"]) .rv { --rv-sunken: var(--surface-sunken); --rv-pressed: var(--surface); }
        .rv :global(.card) { background: var(--surface); border: 1px solid var(--border); border-radius: 22px; padding: 28px 26px; min-width: 0; }
        .rv :global(h2) { font-size: 19px; font-weight: 700; letter-spacing: -0.02em; line-height: 1.4; color: var(--fg); }
        .rv :global(.sub) { font-size: 14px; color: var(--fg-muted); margin-top: 4px; }
        .rv :global(.num) { font-variant-numeric: tabular-nums; }
        .rv :global(.seg) { display: inline-flex; gap: 2px; background: var(--surface-sunken); border-radius: 12px; padding: 3px; margin-bottom: 22px; max-width: 100%; }
        .rv :global(.seg button) { border: 0; background: transparent; border-radius: 9px; padding: 7px 14px; font-size: 14px; font-weight: 600; color: var(--fg-subtle); white-space: nowrap; }
        .rv :global(.seg button[aria-pressed="true"]) { background: var(--rv-pressed); color: var(--fg); box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08); }
        .rv :global(.big) { font-size: 64px; font-weight: 800; letter-spacing: -0.04em; line-height: 1; color: var(--fg); }
        .rv :global(.big small) { font-size: 28px; font-weight: 700; margin-left: 2px; }
        .rv :global(.line1) { font-size: 21px; font-weight: 700; letter-spacing: -0.02em; margin-top: 14px; line-height: 1.45; color: var(--fg); }
        .rv :global(.line2) { font-size: 17px; color: var(--fg-muted); margin-top: 6px; }
        .rv :global(.bars) { margin-top: 22px; display: grid; gap: 10px; }
        .rv :global(.bar) { display: grid; grid-template-columns: 118px minmax(0, 1fr) 52px; align-items: center; gap: 10px; font-size: 13px; color: var(--fg-muted); }
        .rv :global(.bar span) { min-width: 0; line-height: 1.35; }
        .rv :global(.bar .t) { height: 10px; border-radius: 5px; background: var(--rv-sunken); overflow: hidden; }
        .rv :global(.bar .t i) { display: block; height: 100%; border-radius: 5px; transition: width 0.3s; }
        .rv :global(.bar b) { text-align: right; color: var(--fg); font-weight: 700; }
        .rv :global(.fine) { font-size: 12px; color: var(--fg-subtle); margin-top: 14px; }
        .rv :global(.vs) { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; margin-top: 20px; }
        .rv :global(.vs div) { background: var(--rv-sunken); border-radius: 16px; padding: 16px; min-width: 0; }
        .rv :global(.vs p) { font-size: 13px; color: var(--fg-muted); }
        .rv :global(.vs strong) { display: block; font-size: 20px; font-weight: 800; margin-top: 4px; }
        .rv :global(ol.rules) { list-style: none; margin-top: 18px; display: grid; gap: 20px; counter-reset: r; }
        .rv :global(ol.rules li) { counter-increment: r; display: grid; grid-template-columns: 28px minmax(0, 1fr); gap: 4px 10px; }
        .rv :global(ol.rules li::before) { content: counter(r); font-size: 17px; font-weight: 800; color: var(--accent); }
        .rv :global(ol.rules p) { font-size: 17px; font-weight: 600; line-height: 1.45; letter-spacing: -0.01em; color: var(--fg); }
        .rv :global(ol.rules span) { grid-column: 2; font-size: 13px; color: var(--fg-subtle); }
        .rv :global(.list) { margin-top: 10px; }
        .rv :global(.row) { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 14px 0; width: 100%; }
        .rv :global(.row.btn) { border: 0; background: transparent; text-align: left; color: inherit; font: inherit; }
        .rv :global(.row .l) { display: block; flex: 1; min-width: 0; }
        .rv :global(.row .tk) { display: block; font-size: 17px; font-weight: 700; color: var(--fg); }
        .rv :global(.row .meta) { display: block; font-size: 13px; color: var(--fg-subtle); margin-top: 1px; }
        .rv :global(.row .r) { display: block; text-align: right; flex-shrink: 0; }
        .rv :global(.row .r b) { display: block; font-size: 17px; font-weight: 700; }
        .rv :global(.row .r .say) { display: block; font-size: 13px; color: var(--fg-muted); margin-top: 1px; }
        .rv :global(.chev) { flex-shrink: 0; color: var(--fg-subtle); transition: transform 0.2s; }
        .rv :global(.chev.on) { transform: rotate(180deg); }
        .rv :global(.why) { background: var(--rv-sunken); border-radius: 14px; padding: 16px; margin: 0 0 10px; font-size: 14px; line-height: 1.6; color: var(--fg); }
        .rv :global(.why p + p) { margin-top: 10px; }
        .rv :global(.why b) { display: block; font-size: 12px; color: var(--fg-subtle); font-weight: 600; margin-bottom: 2px; }
        .rv :global(.text-btn) { border: 0; background: var(--accent-soft); color: var(--accent); font-weight: 700; border-radius: 10px; padding: 9px 14px; margin-top: 14px; font-size: 14px; }
        .rv :global(.chart) { margin-top: 18px; }
        .rv :global(.chart svg) { width: 100%; height: auto; display: block; }
        @media (max-width: 480px) {
          .rv :global(.card) { padding: 24px 20px; border-radius: 18px; }
          .rv :global(.big) { font-size: 56px; }
          .rv :global(.line1) { font-size: 19px; }
          .rv :global(.bar) { grid-template-columns: 96px minmax(0, 1fr) 48px; }
          .rv :global(.seg button) { padding: 7px 12px; }
        }
      `}</style>
    </div>
  );
}

// 주별 7일 적중률 줄 그림 — 인라인 SVG, 폭은 실제 카드 폭을 따라간다(작은 화면에서 글자가 줄어들지 않게)
function WeekChart({ pts, label, hitWord }: { pts: Week[]; label: string; hitWord: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(280, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const Ht = 220, P = { l: 34, r: 72, t: 16, b: 28 }, n = pts.length;
  const vals = pts.map(p => p.hit_rate_7d!);
  const lo = Math.min(30, Math.floor(Math.min(...vals) / 10) * 10);
  const hi = Math.max(70, Math.ceil(Math.max(...vals) / 10) * 10);
  const x = (i: number) => P.l + i * (W - P.l - P.r) / (n - 1);
  const y = (v: number) => P.t + (hi - v) / (hi - lo) * (Ht - P.t - P.b);
  // 주 라벨이 겹치지 않게 48px 마다 하나, 마지막 주는 항상
  const step = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((W - P.l - P.r) / 48))));
  const last = pts[n - 1];
  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${W} ${Ht}`} role="img" aria-label={label}>
        {[lo, 50, hi].map(v => (
          <g key={v}>
            <line x1={P.l} x2={W - P.r} y1={y(v)} y2={y(v)} stroke="var(--border-strong)" strokeDasharray={v === 50 ? undefined : "2 4"} />
            <text x={P.l - 8} y={y(v) + 4} textAnchor="end" fontSize="11" fill="var(--fg-subtle)">{v}%</text>
          </g>
        ))}
        <path d={pts.map((p, i) => `${i ? "L" : "M"}${x(i)} ${y(p.hit_rate_7d!)}`).join(" ")}
          fill="none" stroke="var(--accent)" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
        {pts.map((p, i) => (
          <g key={p.week_start}>
            <circle cx={x(i)} cy={y(p.hit_rate_7d!)} r="4" fill="var(--surface)" stroke="var(--accent)" strokeWidth="2" />
            {(i % step === 0 || i === n - 1) && (i === n - 1 || n - 1 - i >= step) && (
              <text x={x(i)} y={Ht - 8} textAnchor="middle" fontSize="11" fill="var(--fg-subtle)">{mmdd(p.week_start)}</text>
            )}
          </g>
        ))}
        <text x={x(n - 1) + 10} y={y(last.hit_rate_7d!) + 4} fontSize="12" fontWeight="700" fill="var(--accent)">
          {Math.round(last.hit_rate_7d!)}% {hitWord}
        </text>
      </svg>
    </div>
  );
}
