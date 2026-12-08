import { describe, expect, it } from 'vitest'
import { formatPrice, validPrice } from './format'

describe('decimal prices', () => {
  it('renders string precision without Number conversion', () => {
    expect(formatPrice('12345678901234567890.000000000000000001')).toBe('12,345,678,901,234,567,890.000000000000000001')
  })
  it('rejects zero, negative values, grouping and scientific notation', () => {
    for (const invalid of ['0.00', '-5', '1,000', '1e-8', 'Infinity', '']) expect(validPrice(invalid)).toBe(false)
    expect(validPrice('0.00000001')).toBe(true)
  })
})
