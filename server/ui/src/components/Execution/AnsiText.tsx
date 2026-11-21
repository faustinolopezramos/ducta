import React from "react";

/**
 * ANSI SGR colours mapped onto the theme tokens. Logs render on the app's own
 * ground (light or dark), so a fixed terminal palette (this used to be
 * Dracula, made for black) left yellow and white unreadable in light mode.
 * Black and white map to the text colour so they never vanish on either
 * ground; bright variants share their base colour.
 */
const ANSI_COLORS: Record<string, string> = {
  "30": "var(--text)",           // black
  "31": "var(--danger)",         // red
  "32": "var(--success)",        // green
  "33": "var(--warning-strong)", // yellow
  "34": "var(--primary)",        // blue
  "35": "var(--brand-strong)",   // magenta
  "36": "var(--primary)",        // cyan
  "37": "var(--text)",           // white
  "90": "var(--text-dim)",       // gray
  "91": "var(--danger)",
  "92": "var(--success)",
  "93": "var(--warning-strong)",
  "94": "var(--primary)",
  "95": "var(--brand-strong)",
  "96": "var(--primary)",
  "97": "var(--text)",
};

export function AnsiText({ text }: { text: string }) {
  if (!text.includes("\u001b[")) return <>{text}</>;

  // ANSI SGR sequences are defined by the ESC (U+001B) control character, so
  // matching one is the whole job here.
  // eslint-disable-next-line no-control-regex
  const parts = text.split(/\u001b\[(\d+(?:;\d+)*)m/);
  const result: React.ReactNode[] = [];
  let currentColor: string | undefined;
  let isBold = false;
  let isDim = false;

  for (let i = 0; i < parts.length; i++) {
    if (i % 2 === 1) {
      // Escape sequence
      const codes = parts[i].split(";");
      for (const code of codes) {
        if (code === "0") {
          currentColor = undefined;
          isBold = false;
          isDim = false;
        } else if (code === "1") {
          isBold = true;
          isDim = false;
        } else if (code === "2") {
          isDim = true;
          isBold = false;
        } else if (ANSI_COLORS[code]) {
          currentColor = ANSI_COLORS[code];
        }
      }
    } else {
      // Text content
      const content = parts[i];
      if (content) {
        result.push(
          <span
            key={i}
            style={{
              color: currentColor,
              fontWeight: isBold ? "bold" : "normal",
              opacity: isDim ? 0.6 : 1,
            }}
          >
            {content}
          </span>
        );
      }
    }
  }

  return <>{result}</>;
}
