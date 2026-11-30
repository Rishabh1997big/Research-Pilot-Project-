import type { ElementType, ReactNode } from "react";

/** Text split into masked characters for the headline animation. Screen readers get the plain line (aria-label);
 * words never break across lines. `italic` words are set in the display italic. */
export default function SplitText({
  text,
  italic = [],
  as: Tag = "span",
  className = "",
  charClass = "split-char",
}: {
  text: string;
  italic?: string[];
  as?: ElementType;
  className?: string;
  charClass?: string;
}): ReactNode {
  const words = text.split(" ");
  return (
    <Tag className={className} aria-label={text}>
      {words.map((word, w) => {
        const isItalic = italic.includes(word.replace(/[.,!?]/g, ""));
        return (
          <span key={w} aria-hidden className="inline-block whitespace-nowrap">
            {word.split("").map((char, c) => (
              <span key={c} className="inline-block overflow-hidden pb-[0.16em] align-bottom">
                <span className={`inline-block ${charClass}`}>{isItalic ? <em>{char}</em> : char}</span>
              </span>
            ))}
            {w < words.length - 1 ? <span className="inline-block">&nbsp;</span> : null}
          </span>
        );
      })}
    </Tag>
  );
}
