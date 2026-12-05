import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

/* GAIA's UI in the ecosystem's five languages (en/ru/es/fr/zh), the same pattern as ai-service-mesh's
 * LocaleContext + LangSwitcher. Terms follow docs/localization-glossary.md: product and policy names stay Latin
 * (GAIA, Metis, Pay-on-Verified), escrow = эскроу / depósito en garantía / séquestre / 托管, sensor = датчик,
 * capture = списание / cobro / débit / 扣费, plausibility = правдоподобие / plausibilidad / plausibilité / 合理性.
 *
 * Order of choice: ?lang= in the address (a shareable link), then the language the visitor picked earlier in this
 * browser, otherwise English. The browser's own language is not used: the default is English (owner, 2026-12-05). */

export const SUPPORTED_LOCALES = ["en", "ru", "es", "fr", "zh"] as const;
export type Locale = (typeof SUPPORTED_LOCALES)[number];
export const LANG_STORAGE_KEY = "gaia-lang";

type Dict = Record<string, string>;

export const I18N: Record<Locale, Dict> = {
  en: {
    doc_title: "GAIA — physical-world oracle gateway",
    subtitle: "physical-world oracle gateway · pay-on-verified sensor fleet",
    legend_capture: "verified → escrow captured",
    legend_refund: "refused → payment refunded",
    verifier: "PLAUSIBILITY VERIFIER",
    verdict_ok: "{id} · verified · captured ${amount}",
    verdict_refund: "{id} · refused · refunded",
    tally: "pay-on-verified · Metis-gated escrow · settled ${amount}",
    scene_error: "scene error",
    language: "Language",
  },
  ru: {
    doc_title: "GAIA — шлюз физических оракулов",
    subtitle: "шлюз физических оракулов · флот датчиков с Pay-on-Verified",
    legend_capture: "проверено → списано из эскроу",
    legend_refund: "отклонено → платёж возвращён",
    verifier: "ПРОВЕРКА ПРАВДОПОДОБИЯ",
    verdict_ok: "{id} · проверено · списано ${amount}",
    verdict_refund: "{id} · отклонено · возвращено",
    tally: "Pay-on-Verified · эскроу под контролем Metis · рассчитано ${amount}",
    scene_error: "ошибка сцены",
    language: "Язык",
  },
  es: {
    doc_title: "GAIA — pasarela de oráculos físicos",
    subtitle: "pasarela de oráculos físicos · flota de sensores Pay-on-Verified",
    legend_capture: "verificado → cobro del depósito en garantía",
    legend_refund: "rechazado → pago reembolsado",
    verifier: "VERIFICADOR DE PLAUSIBILIDAD",
    verdict_ok: "{id} · verificado · cobrado ${amount}",
    verdict_refund: "{id} · rechazado · reembolsado",
    tally: "Pay-on-Verified · depósito en garantía controlado por Metis · liquidado ${amount}",
    scene_error: "error de escena",
    language: "Idioma",
  },
  fr: {
    doc_title: "GAIA — passerelle d'oracles physiques",
    subtitle: "passerelle d'oracles physiques · flotte de capteurs Pay-on-Verified",
    legend_capture: "vérifié → débit du séquestre",
    legend_refund: "refusé → paiement remboursé",
    verifier: "VÉRIFICATEUR DE PLAUSIBILITÉ",
    verdict_ok: "{id} · vérifié · débité ${amount}",
    verdict_refund: "{id} · refusé · remboursé",
    tally: "Pay-on-Verified · séquestre contrôlé par Metis · réglé ${amount}",
    scene_error: "erreur de scène",
    language: "Langue",
  },
  zh: {
    doc_title: "GAIA — 物理预言机网关",
    subtitle: "物理预言机网关 · Pay-on-Verified 传感器机队",
    legend_capture: "已验证 → 托管扣费",
    legend_refund: "已拒绝 → 付款退回",
    verifier: "合理性验证器",
    verdict_ok: "{id} · 已验证 · 扣费 ${amount}",
    verdict_refund: "{id} · 已拒绝 · 已退款",
    tally: "Pay-on-Verified · Metis 把关的托管 · 已结算 ${amount}",
    scene_error: "场景错误",
    language: "语言",
  },
};

export function normalizeLocale(value: string | null | undefined): Locale {
  const code = String(value || "").trim().toLowerCase().split(/[-_]/)[0];
  return (SUPPORTED_LOCALES as readonly string[]).includes(code) ? (code as Locale) : "en";
}

export function initialLocale(): Locale {
  try {
    const fromUrl = new URLSearchParams(window.location.search).get("lang");
    if (fromUrl) return normalizeLocale(fromUrl);
  } catch { /* no window */ }
  try {
    const stored = localStorage.getItem(LANG_STORAGE_KEY);
    if (stored) return normalizeLocale(stored);
  } catch { /* storage blocked */ }
  return "en";
}

export function translate(lang: Locale, key: string, vars: Record<string, string> = {}): string {
  const text = I18N[lang]?.[key] ?? I18N.en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (m, name) => (name in vars ? vars[name] : m));
}

type Ctx = { lang: Locale; setLang: (l: Locale) => void; t: (key: string, vars?: Record<string, string>) => string };
const LocaleContext = createContext<Ctx | null>(null);

export function LocaleProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Locale>(() => initialLocale());
  const setLang = useCallback((l: Locale) => {
    setLangState(l);
    try { localStorage.setItem(LANG_STORAGE_KEY, l); } catch { /* storage blocked */ }
    try {
      const url = new URL(window.location.href);
      if (url.searchParams.has("lang")) { url.searchParams.set("lang", l); window.history.replaceState(null, "", url); }
    } catch { /* no history */ }
  }, []);
  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = translate(lang, "doc_title");
  }, [lang]);
  const t = useCallback((key: string, vars?: Record<string, string>) => translate(lang, key, vars), [lang]);
  const value = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t]);
  return <LocaleContext.Provider value={value}>{children}</LocaleContext.Provider>;
}

export function useLocale(): Ctx {
  const ctx = useContext(LocaleContext);
  if (!ctx) throw new Error("useLocale outside LocaleProvider");
  return ctx;
}

export function LangSwitcher() {
  const { lang, setLang, t } = useLocale();
  return (
    <div className="lang-switcher" role="group" aria-label={t("language")}>
      {SUPPORTED_LOCALES.map((code) => (
        <button key={code} type="button" lang={code} aria-pressed={lang === code}
                className={lang === code ? "active" : ""} onClick={() => setLang(code)}>
          {code}
        </button>
      ))}
    </div>
  );
}
