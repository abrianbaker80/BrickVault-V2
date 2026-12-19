import { expect } from '@playwright/test'
import { test } from './trusted'
import { addFinancialAmounts, displayFinancialAmount } from '../src/financialAmounts'
import { minorDifference, minorText, parseAllocation, receiptTotal, scaledMinor, sumMinor } from '../src/minorAmounts'
import { fractionDigits, money, parseMoney, receiptCost } from '../src/receiving'

test('thousandths stay exact across quantities and currencies without changing selling prices', () => {
  const usd = fractionDigits('USD')
  expect(receiptTotal('', 3, usd)).toBeNull()
  expect(receiptTotal('0.000', 3, usd)).toBe(0)
  expect(receiptTotal('0.005', 3, usd)).toBe(1.5)
  expect(receiptTotal('.001', 3, usd)).toBe(0.3)
  expect(receiptTotal('0.015', 2, usd)).toBe(3)
  expect(receiptTotal('0.005', 3, fractionDigits('JPY'))).toBe(0.015)
  expect(receiptTotal('0.005', 3, fractionDigits('JOD'))).toBe(15)
  expect(receiptTotal('0.005', 3, fractionDigits('CLF'))).toBe(150)
  expect(receiptTotal('1000.000', 1000, usd)).toBe(100_000_000)
  expect(() => receiptTotal('1000.001', 1000, usd)).toThrow(/range/)
  for (const value of ['-0.001', '1e-3', '0.0001', '1.2345', '1.0010', '.']) {
    expect(() => receiptTotal(value, 10, usd)).toThrow(/3 decimal places/)
  }
  expect(() => parseMoney('0.005', 'USD')).toThrow()
  expect(parseMoney('1.23', 'USD')).toBe(123)
  expect(parseAllocation('0.005', usd)).toBe(0.5)
  expect(parseAllocation('0.0001', fractionDigits('CLF'))).toBe(1)
  expect(() => parseAllocation('0.0001', usd)).toThrow()
})

test('precise basis, invoice strings, recovery and profit avoid floating point drift', () => {
  expect(sumMinor([0.1, 0.2])).toBe(scaledMinor(0.3))
  expect(minorText(sumMinor([0.1, 0.2, -1]))).toBe('-0.7')
  expect(sumMinor(['999999999999999999.999', 0.001])).toBe(scaledMinor('1000000000000000000'))
  expect(minorDifference(233.3, 200.3)).toBe('33')
  expect(minorDifference(33, 3.7)).toBe('29.3')
  expect(() => scaledMinor('0.0001')).toThrow()
  const show = (value: number | string | null, currency = 'USD') => money(value, currency).replace(/\s/g, ' ')
  expect(show(null)).toBe('Unknown')
  expect(show('0.000')).toBe('USD 0.00')
  expect(show('1.500')).toBe('USD 0.015')
  expect(show(-0.1)).toBe('-USD 0.001')
  expect(show(200.3)).toBe('USD 2.003')
  expect(show('999999999999999999.9')).toBe('USD 9,999,999,999,999,999.999')
  expect(show(0.001, 'JPY')).toBe('JPY 0.001')
  expect(show(1234, 'JOD')).toBe('JOD 1.234')
  expect(show(1, 'CLF')).toBe('CLF 0.0001')
  expect(receiptCost(123, 'USD', 'precision-unknown')).toContain('precision unknown')
  expect(displayFinancialAmount(addFinancialAmounts('1.00', '-0.015'), 'USD')).toBe('USD 0.985')
})
