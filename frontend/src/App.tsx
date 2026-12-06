import { Component, ReactNode, Suspense, useEffect, useState } from "react";
import { CosmicCanvas } from "./CosmicCanvas";
import Scene from "./scenes/gaia";
import { LangSwitcher, LocaleProvider, translate, initialLocale, useLocale } from "./i18n";

/* GAIA — physical-world oracle gateway.
 *
 * A lean standalone R3F app: one cosmic canvas, one signature scene, and a
 * minimal title overlay. GAIA is a SEPARATE satellite from the 17-strong math
 * oracle portal — it does not appear in oracles.ts / sceneLoaders.ts. */

class ErrorBoundary extends Component<{ children: ReactNode }, { err: string | null }> {
  state = { err: null as string | null };
  static getDerivedStateFromError(e: any) { return { err: String(e?.message || e) }; }
  render() {
    if (this.state.err)
      return <div style={{ position: "fixed", left: 30, bottom: 60, color: "#ef4444", fontSize: 12, zIndex: 10 }}>{translate(initialLocale(), "scene_error")}: {this.state.err}</div>;
    return this.props.children;
  }
}

export function App() {
  return (
    <LocaleProvider>
      <Page />
    </LocaleProvider>
  );
}

const LINKS: { key: string; href: string }[] = [
  { key: "link_atlas", href: "https://atlas.modelmarket.dev/" },
  { key: "link_caps", href: "/ai-market/v2/manifest" },
  { key: "link_source", href: "https://github.com/alexar76/gaia" },
  { key: "link_hub", href: "https://modelmarket.dev/" },
];

/** The scene moves without end; WCAG 2.2.2 asks for a way to stop it, and a visitor who asked the system for less
 *  motion gets it paused from the start (one still frame; dragging the view still works). */
function usePaused(): [boolean, (v: boolean) => void] {
  const query = typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  const [paused, setPaused] = useState<boolean>(() => !!query?.matches);
  useEffect(() => {
    if (!query) return;
    const onChange = (e: MediaQueryListEvent) => setPaused(e.matches);
    query.addEventListener?.("change", onChange);
    return () => query.removeEventListener?.("change", onChange);
  }, [query]);
  return [paused, setPaused];
}

function Page() {
  const { t } = useLocale();
  const [paused, setPaused] = usePaused();
  return (
    <>
      <header className="overlay">
        <h1>GAIA</h1>
        <p>{t("subtitle")}</p>
        <nav className="links" aria-label={t("nav")}>
          {LINKS.map((l) => (
            <a key={l.key} href={l.href} {...(l.href.startsWith("http") ? { rel: "noopener" } : {})}>{t(l.key)}</a>
          ))}
          <button type="button" className="pause" aria-pressed={paused} onClick={() => setPaused(!paused)}>
            {paused ? t("play") : t("pause")}
          </button>
        </nav>
      </header>
      <LangSwitcher />
      <div className="legend">
        <div className="row capture"><span className="dot" /> {t("legend_capture")}</div>
        <div className="row refund"><span className="dot" /> {t("legend_refund")}</div>
      </div>
      <main className="stage">
        <p id="scene-desc" className="sr-only">{t("scene_desc")}</p>
        <div className="stage" role="img" aria-label={t("scene_label")} aria-describedby="scene-desc">
          <ErrorBoundary>
            <Suspense fallback={null}>
              <CosmicCanvas paused={paused}>
                <Scene />
              </CosmicCanvas>
            </Suspense>
          </ErrorBoundary>
        </div>
      </main>
    </>
  );
}
