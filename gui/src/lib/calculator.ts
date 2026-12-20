/*
  Client-side mirror of the server's bounded integer calculator grammar
  (src/agency/admission/calculator_verification.py).

  This decides only whether an expression is worth sending: the server
  re-validates it with the authoritative parser and computes the expected
  value. Nothing here evaluates the expression - the parser walks the tokens
  and bounds every literal and operation, but never produces an answer the UI
  could show as a result.
*/

export const MAX_EXPRESSION_CHARS = 120
export const MAX_EXPRESSION_TOKENS = 64
export const MAX_EXPRESSION_DEPTH = 12
export const MAX_MAGNITUDE = 10n ** 15n

export type CalculatorProblem =
  | 'grammar'
  | 'tokens'
  | 'literal'
  | 'depth'
  | 'magnitude'

export type CalculatorCheck =
  | { ok: true }
  | { ok: false; problem: CalculatorProblem; reason: string }

const MESSAGES: Record<CalculatorProblem, string> = {
  grammar:
    'Use 1-120 ASCII characters: digits, spaces or tabs, +, -, *, and parentheses. No division, decimals, exponentiation, names, or newlines.',
  tokens: 'Use at most 64 tokens.',
  literal: 'Write whole numbers without leading zeros.',
  depth: 'Use at most 12 nesting levels.',
  magnitude: 'Keep every value and intermediate result within 10^15.',
}

function problem(kind: CalculatorProblem): CalculatorCheck {
  return { ok: false, problem: kind, reason: MESSAGES[kind] }
}

class Bounded {
  private tokens: string[]
  private index = 0

  constructor(tokens: string[]) {
    this.tokens = tokens
  }

  private peek(): string {
    return this.index < this.tokens.length ? this.tokens[this.index] : ''
  }

  private bounded(value: bigint): bigint {
    if (value > MAX_MAGNITUDE || value < -MAX_MAGNITUDE) throw new RangeError('magnitude')
    return value
  }

  atom(depth: number): bigint {
    const token = this.peek()
    if (token === '+' || token === '-' || token === '(') {
      if (depth >= MAX_EXPRESSION_DEPTH) throw new RangeError('depth')
      this.index += 1
      if (token === '(') {
        const value = this.sum(depth + 1)
        if (this.peek() !== ')') throw new SyntaxError('unclosed')
        this.index += 1
        return value
      }
      const value = this.atom(depth + 1)
      return this.bounded(token === '-' ? -value : value)
    }
    if (!/^(0|[1-9][0-9]*)$/.test(token) || token.length > 16) {
      throw new SyntaxError('literal')
    }
    this.index += 1
    return this.bounded(BigInt(token))
  }

  product(depth: number): bigint {
    let value = this.atom(depth)
    while (this.peek() === '*') {
      this.index += 1
      value = this.bounded(value * this.atom(depth))
    }
    return value
  }

  sum(depth: number): bigint {
    let value = this.product(depth)
    while (this.peek() === '+' || this.peek() === '-') {
      const token = this.peek()
      this.index += 1
      const other = this.product(depth)
      value = this.bounded(token === '+' ? value + other : value - other)
    }
    return value
  }

  get consumed(): boolean {
    return this.index === this.tokens.length
  }
}

/**
 * True when the expression satisfies the same bounds the server enforces.
 * The server remains the authority: an accepted expression can still be
 * refused by admission, and only the server computes the expected answer.
 */
export function validateCalculatorExpression(expression: string): CalculatorCheck {
  if (typeof expression !== 'string' || expression.length < 1) return problem('grammar')
  if (expression.length > MAX_EXPRESSION_CHARS) return problem('grammar')
  if (!/^[0-9 \t+*()-]+$/.test(expression)) return problem('grammar')
  const tokens = expression.match(/[0-9]+|[+*()-]/g) ?? []
  if (tokens.length < 1) return problem('grammar')
  if (tokens.length > MAX_EXPRESSION_TOKENS) return problem('tokens')
  const parser = new Bounded(tokens)
  try {
    parser.sum(0)
    if (!parser.consumed) return problem('grammar')
  } catch (error) {
    if (error instanceof RangeError) {
      return problem(error.message === 'depth' ? 'depth' : 'magnitude')
    }
    return problem('literal')
  }
  return { ok: true }
}
