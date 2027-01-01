import { readFileSync, readdirSync } from "node:fs";
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import * as ts from "typescript";
import { LanguageSelect } from "./LanguageSelect";
import { htmlLang, localError, translate, useLanguage, useT } from "./language";
import { findMarkets } from "./format";
import { btc } from "./fixtures.testdata";
import ja from "./locales/catalog";
import { portuguese, spanish } from "./locales/spanishPortuguese";

afterEach(() => {
  cleanup();
  useLanguage.getState().set("zh");
  useLanguage.persist.clearStorage();
});

function Example() {
  const t = useT();
  return <><LanguageSelect /><LanguageSelect label="Profile" /><h1>{t("消息中心", "Messages")}</h1></>;
}

describe("exchange languages", () => {
  it("switches all selectors together and restores a saved locale after reload", () => {
    const view = render(<Example />);
    for (const [key, label] of [["en", "Messages"], ["zh-TW", "訊息中心"], ["ja", "通知センター"],
      ["es", "Mensajes"], ["pt-BR", "Mensagens"]]) {
      fireEvent.change(screen.getByLabelText("Language"), { target: { value: key } });
      expect(screen.getByRole("heading")).toHaveTextContent(label);
      expect(screen.getByLabelText("Profile")).toHaveValue(key);
    }
    view.unmount();
    const value = localStorage.getItem("fd-exchange-language")!;
    useLanguage.getState().set("zh");
    localStorage.setItem("fd-exchange-language", value);
    useLanguage.persist.rehydrate();
    expect(htmlLang(useLanguage.getState().lang)).toBe("pt-BR");
  });

  it("ignores unsupported locales in old persisted preferences", () => {
    localStorage.setItem("fd-exchange-language", JSON.stringify({ state: { lang: "constructor", set: false } }));
    useLanguage.persist.rehydrate();
    expect(htmlLang(useLanguage.getState().lang)).toBe("zh-CN");
    expect(typeof useLanguage.getState().set).toBe("function");
  });

  it("translates exchange terminology and searches localized market names", () => {
    expect(translate["zh-TW"]("账户中心", "Account")).toBe("帳戶中心");
    expect(translate["zh-TW"]("委托价格", "Order price")).toBe("委託價格");
    expect(translate.ja("未收录", "Unknown market")).toBe("Unknown market");
    expect(localError({ response: { data: { error: { code: "duplicate_alert" } } } }, translate.ja))
      .toBe("この価格アラートは登録済みです。");
    for (const term of ["比特幣", "ビットコイン", "ＢＴＣ／ＵＳＤＴ"]) expect(findMarkets([btc], term)).toEqual([btc]);
  });

  it("covers static UI messages and keeps all placeholders in the Japanese catalog", () => {
    const missing = new Set<string>();
    // Read t(zh, en) and [zh, en] pairs using TypeScript's JSX parser, including
    // lazy-loaded screens. Dynamic market names retain the provider's fallback.
    function visit(node: ts.Node) {
      const pair = ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === "t"
        ? node.arguments : ts.isArrayLiteralExpression(node) ? node.elements : undefined;
      if (pair?.length === 2 && ts.isStringLiteral(pair[0]) && ts.isStringLiteral(pair[1])) {
        const key = pair[0].text;
        if (/\p{Script=Han}/u.test(key) && !Object.prototype.hasOwnProperty.call(ja, key)) missing.add(key);
      }
      ts.forEachChild(node, visit);
    }
    for (const name of readdirSync("src/exchange")) {
      if (!/\.tsx?$/.test(name) || name.includes(".test")) continue;
      visit(ts.createSourceFile(name, readFileSync("src/exchange/" + name, "utf8"), ts.ScriptTarget.Latest));
    }
    expect([...missing]).toEqual([]);
    const tokens = (value: string) => (value.match(/\{\w+\}/g) ?? []).sort();
    for (const [source, localized] of Object.entries(ja)) {
      expect(tokens(localized), source).toEqual(tokens(source));
    }
  });

  it("keeps dynamic placeholders in the Spanish and Portuguese catalogs", () => {
    const tokens = (value: string) => (value.match(/\{\w+\}/g) ?? []).sort();
    for (const catalog of [spanish, portuguese]) {
      for (const [source, localized] of Object.entries(catalog)) {
        expect(tokens(localized), source).toEqual(tokens(source));
      }
    }
  });
});
