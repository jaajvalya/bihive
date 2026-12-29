// The formula as tokens, for the chip editor. The server checks the grammar.
export type Token = string;

const TOKEN = /\s*(?:(\{[a-z0-9_]+\})|(\d+(?:\.\d+)?)|([-+*/×÷()]))/y;
const SIGNS: Record<string, string> = { "*": "×", "/": "÷", "-": "−" };

export function toTokens(text: string): Token[] {
  const found: Token[] = [];
  TOKEN.lastIndex = 0;
  for (let match = TOKEN.exec(text); match; match = TOKEN.exec(text)) {
    const [, term, number, symbol] = match;
    found.push(term ?? number ?? ({ "×": "*", "÷": "/" }[symbol] ?? symbol));
  }
  return found;
}

export const toText = (tokens: Token[]) => tokens.join(" ");
export const isTerm = (token: Token) => token.startsWith("{");
export const sign = (token: Token) => SIGNS[token] ?? token;

/** A plain check while typing, so the preview does not ask the server about half a formula. */
export function complete(tokens: Token[]): boolean {
  let depth = 0;
  let operand = true;
  for (const token of tokens) {
    if (operand) {
      if (token === "(") depth += 1;
      else if (isTerm(token) || /^\d/.test(token)) operand = false;
      else return false;
    } else if (token === ")") {
      depth -= 1;
      if (depth < 0) return false;
    } else if ("+-*/".includes(token)) operand = true;
    else return false;
  }
  return tokens.length > 0 && !operand && depth === 0;
}
