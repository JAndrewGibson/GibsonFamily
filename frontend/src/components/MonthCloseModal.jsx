import React, { useEffect, useState } from 'react';
import { apiFetch, formatDateInTimezone } from '../api';
import InfoTip from './InfoTip';
import {
  AlertTriangle,
  ArrowRight,
  Check,
  CheckCircle2,
  Clock,
  ExternalLink,
  Info,
  PiggyBank,
  RotateCcw,
  Sparkles,
  Wallet,
  X,
} from 'lucide-react';

function fmtMoney(val) {
  const num = Number(val || 0);
  return num.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtSignedMoney(val) {
  const num = Number(val || 0);
  const sign = num > 0 ? '+' : num < 0 ? '-' : '';
  return `${sign}$${Math.abs(num).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function MonthCloseModal({
  isOpen,
  onClose,
  selectedMonth,
  activePartner,
  onMonthClosed,
  onViewRecap,
}) {
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState(null);
  const [closing, setClosing] = useState(false);
  const [reopening, setReopening] = useState(false);
  const [transferring, setTransferring] = useState(false);

  // Transfer to savings state
  const [selectedSavingsAccountId, setSelectedSavingsAccountId] = useState('');
  const [transferAmount, setTransferAmount] = useState('');
  const [recordTransferChecked, setRecordTransferChecked] = useState(true);
  const [notes, setNotes] = useState('');

  const loadStatus = async () => {
    if (!selectedMonth) return;
    setLoading(true);
    try {
      const res = await apiFetch(`/api/finance/month-close-status?month=${selectedMonth}`);
      setStatus(res);
      if (res?.savings_accounts?.length > 0) {
        setSelectedSavingsAccountId(String(res.savings_accounts[0].id));
      }
      const defaultTransfer =
        res?.remaining_savings_transfer ?? res?.recommended_savings_transfer ?? res?.leftover_amount ?? 0;
      setTransferAmount(defaultTransfer ? String(defaultTransfer) : '0.00');
    } catch (err) {
      console.error('Failed to load month close status:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadStatus();
    }
  }, [isOpen, selectedMonth]);

  if (!isOpen) return null;

  const handleCloseMonth = async () => {
    setClosing(true);
    try {
      const res = await apiFetch('/api/finance/close-month', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          month: selectedMonth,
          transferred_to_savings: false,
          savings_account_id: null,
          transfer_amount: 0,
          notes: notes.trim(),
        }),
      });
      if (res?.closed) {
        if (onMonthClosed) onMonthClosed(res);
        if (onViewRecap) onViewRecap(selectedMonth);
        onClose();
      }
    } catch (err) {
      alert(`Error closing month: ${err.message}`);
    } finally {
      setClosing(false);
    }
  };

  const handleReopenMonth = async () => {
    if (!window.confirm(`Re-open ${status?.month_label || selectedMonth}? This will unlock the month so you can edit transactions and budgets.`)) {
      return;
    }
    setReopening(true);
    try {
      await apiFetch('/api/finance/reopen-month', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ month: selectedMonth }),
      });
      await loadStatus();
      if (onMonthClosed) onMonthClosed({ reopened: true });
    } catch (err) {
      alert(`Error reopening month: ${err.message}`);
    } finally {
      setReopening(false);
    }
  };

  const handleExecuteTransferOnly = async () => {
    if (!selectedSavingsAccountId) {
      alert('Please select a destination savings account.');
      return;
    }
    setTransferring(true);
    try {
      await apiFetch('/api/finance/month-close/transfer-savings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          month: selectedMonth,
          savings_account_id: Number(selectedSavingsAccountId),
          amount: Number(transferAmount) || 0,
        }),
      });
      await loadStatus();
      if (onMonthClosed) onMonthClosed({ transferred: true });
    } catch (err) {
      alert(`Transfer failed: ${err.message}`);
    } finally {
      setTransferring(false);
    }
  };

  const isClosed = Boolean(status?.is_closed);
  const leftoverAmt = Number(status?.leftover_amount || 0);
  const excessIncomeAmt = Number(status?.excess_income || 0);
  const recommendedTransferAmt = Number(status?.recommended_savings_transfer ?? leftoverAmt);
  const allocatedToSavings = Number(status?.allocated_to_savings ?? status?.overview?.allocated_to_savings ?? 0);
  const remainingTransferAmt = Number(
    status?.remaining_savings_transfer ?? Math.max(0, Number((recommendedTransferAmt - allocatedToSavings).toFixed(2)))
  );
  const savingsTargetMet = Boolean(
    status?.savings_transfer_target_met ??
      (allocatedToSavings >= recommendedTransferAmt && (recommendedTransferAmt > 0 || allocatedToSavings > 0))
  );
  const cushionExcessAmt = Number(
    status?.cushion_excess_saved ??
      status?.buffer_swept_to_savings ??
      status?.overview?.cushion_excess_saved ??
      status?.overview?.buffer_swept_to_savings ??
      0
  );
  const bufferMoney = Number(status?.buffer_money ?? status?.overview?.buffer_money ?? 0);
  const allocatedSavingsRatePct = Number(
    status?.allocated_savings_rate_pct ?? status?.overview?.savings_rate_pct ?? 0
  );
  const projectedIncomeAmt = Number(status?.projected_income || 0);
  const incomeVsProjectedPct = Number(status?.income_vs_projected_pct || 0);
  const exceededIncome = Boolean(status?.exceeded_income_projection && excessIncomeAmt > 0);
  const leftoverCats = (status?.leftover_categories || []).filter(
    (c) => c.leftover > 0 && !String(c.category || '').toLowerCase().includes('saving')
  );
  const rolloverCats = status?.rollover_categories || [];
  const savingsGoalCats = status?.savings_goal_categories || [];
  const bufferTooltip =
    'Buffer Money is your unallocated monthly surplus (earned inflow minus expenses and Savings category allocations). It stays in your checking account as a cash cushion and is NOT counted as allocated savings.';

  return (
    <div className="finance-modal-backdrop" onClick={onClose} style={{ zIndex: 1050 }}>
      <div
        className="finance-modal-card finance-modal-lg month-close-card"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: '680px' }}
      >
        {/* Header */}
        <div className="finance-modal-header" style={{ padding: '1rem 1.25rem' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
              <h3 style={{ margin: 0, fontSize: '1.15rem' }}>
                {status?.month_label || selectedMonth} Month-End & Closing
              </h3>
              {isClosed ? (
                <span className="badge badge-success">
                  ✓ Closed
                </span>
              ) : status?.is_eligible ? (
                <span className="badge badge-warning">
                  Ready to Close
                </span>
              ) : (
                <span className="badge badge-neutral">
                  In Progress ({status?.days_until_eligible || 0}d until prompt)
                </span>
              )}
            </div>
            <p style={{ margin: '0.25rem 0 0 0', color: 'var(--text-muted)', fontSize: '0.82rem' }}>
              Review month-end tasks, confirm savings & buffer allocations, and generate your recap.
            </p>
          </div>
          <button
            type="button"
            className="btn-icon-subtle month-close-x-btn"
            onClick={onClose}
            aria-label="Close modal"
            title="Close"
          >
            <X size={18} />
          </button>
        </div>

        {/* Body */}
        <div className="finance-modal-body" style={{ padding: '1.25rem' }}>
          {loading ? (
            <div style={{ textAlign: 'center', padding: '2.5rem 0', color: 'var(--text-muted)' }}>
              Loading month-end status...
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>
              {/* Closed Status Banner */}
              {isClosed && (
                <div
                  style={{
                    background: 'rgba(16, 185, 129, 0.12)',
                    border: '1px solid rgba(16, 185, 129, 0.35)',
                    borderRadius: '12px',
                    padding: '0.9rem 1.1rem',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '0.75rem',
                    flexWrap: 'wrap',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                    <CheckCircle2 size={20} color="#10b981" />
                    <div>
                      <div style={{ fontWeight: 600, fontSize: '0.9rem', color: '#10b981' }}>
                        This month was closed on{' '}
                        {status.closed_at ? formatDateInTimezone(status.closed_at) : 'earlier'}
                        {status.closed_by_partner_name ? ` by ${status.closed_by_partner_name}` : ''}.
                      </div>
                      <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '0.35rem', flexWrap: 'wrap', marginTop: '0.15rem' }}>
                        <span>
                          Allocated <strong style={{ color: '#10b981' }}>${fmtMoney(allocatedToSavings)}</strong> to Savings ({allocatedSavingsRatePct}%)
                        </span>
                        <span>•</span>
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.25rem' }}>
                          <strong>${fmtMoney(bufferMoney)}</strong> Buffer Money (not allocated to savings)
                          <InfoTip text={bufferTooltip} size={13} />
                        </span>
                      </div>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '0.5rem' }}>
                    <button
                      className="btn btn-secondary btn-sm"
                      onClick={() => onViewRecap && onViewRecap(selectedMonth)}
                      style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}
                    >
                      <Sparkles size={14} color="#f59e0b" />
                      View Recap
                    </button>
                    <button
                      className="btn btn-secondary btn-sm"
                      onClick={handleReopenMonth}
                      disabled={reopening}
                      style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', color: 'var(--text-muted)' }}
                    >
                      <RotateCcw size={13} />
                      {reopening ? 'Reopening...' : 'Re-Open'}
                    </button>
                  </div>
                </div>
              )}

              {/* Financial Snapshot Summary */}
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))',
                  gap: '0.75rem',
                }}
              >
                <div style={{ background: 'var(--bg-panel)', padding: '0.75rem 0.9rem', borderRadius: '10px', border: '1px solid var(--border)' }}>
                  <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase', fontWeight: 600 }}>
                    Earned Inflow
                  </div>
                  <div style={{ fontSize: '1.1rem', fontWeight: 700, marginTop: '0.2rem', color: '#10b981' }}>
                    ${fmtMoney(status.overview?.total_income || status.total_income)}
                  </div>
                  {projectedIncomeAmt > 0 && (
                    <div style={{ fontSize: '0.7rem', color: exceededIncome ? '#10b981' : 'var(--text-muted)', marginTop: '0.15rem', fontWeight: exceededIncome ? 600 : 400 }}>
                      Proj: ${fmtMoney(projectedIncomeAmt)}
                      {exceededIncome ? ` (+$${fmtMoney(excessIncomeAmt)} / +${incomeVsProjectedPct}%)` : ''}
                    </div>
                  )}
                </div>

                <div style={{ background: 'var(--bg-panel)', padding: '0.75rem 0.9rem', borderRadius: '10px', border: '1px solid var(--border)' }}>
                  <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase', fontWeight: 600 }}>
                    Net Spent
                  </div>
                  <div style={{ fontSize: '1.1rem', fontWeight: 700, marginTop: '0.2rem', color: '#f43f5e' }}>
                    ${fmtMoney(status.overview?.total_spent || status.total_spend)}
                  </div>
                </div>

                <div style={{ background: 'var(--bg-panel)', padding: '0.75rem 0.9rem', borderRadius: '10px', border: '1px solid var(--border)' }}>
                  <div style={{ fontSize: '0.72rem', color: 'var(--text-muted)', textTransform: 'uppercase', fontWeight: 600 }}>
                    Net Cash Flow
                  </div>
                  <div style={{ fontSize: '1.1rem', fontWeight: 700, marginTop: '0.2rem', color: '#06b6d4' }}>
                    {fmtSignedMoney(status.overview?.net_cashflow || status.net_cashflow)}
                  </div>
                </div>

                <div
                  style={{
                    background: 'rgba(99, 102, 241, 0.1)',
                    border: '1px solid rgba(99, 102, 241, 0.35)',
                    padding: '0.75rem 0.9rem',
                    borderRadius: '10px',
                  }}
                >
                  <div style={{ fontSize: '0.72rem', color: '#a5b4fc', textTransform: 'uppercase', fontWeight: 600 }}>
                    {excessIncomeAmt > 0 ? 'Total Savings Surplus' : 'Non-Rollover Leftover'}
                  </div>
                  <div style={{ fontSize: '1.1rem', fontWeight: 800, marginTop: '0.2rem', color: '#818cf8' }}>
                    ${fmtMoney(recommendedTransferAmt)}
                  </div>
                </div>
              </div>

              {exceededIncome && (
                <div
                  style={{
                    background: 'linear-gradient(135deg, rgba(16, 185, 129, 0.16) 0%, rgba(6, 182, 212, 0.12) 100%)',
                    border: '1px solid rgba(16, 185, 129, 0.4)',
                    borderRadius: '12px',
                    padding: '0.9rem 1.1rem',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '0.75rem',
                  }}
                >
                  <Sparkles size={22} color="#10b981" style={{ flexShrink: 0 }} />
                  <div style={{ fontSize: '0.84rem', lineHeight: 1.4 }}>
                    <strong style={{ color: '#10b981', display: 'block', fontSize: '0.92rem' }}>
                      Congratulations! You exceeded your income projection!
                    </strong>
                    Your actual income (${fmtMoney(status.overview?.total_income || status.total_income)}) beat your
                    projected income (${fmtMoney(projectedIncomeAmt)}) by{' '}
                    <strong>+${fmtMoney(excessIncomeAmt)} (+{incomeVsProjectedPct}%)</strong>.
                    {savingsTargetMet
                      ? ` You've already allocated $${fmtMoney(allocatedToSavings)} to Savings — covering your entire $${fmtMoney(recommendedTransferAmt)} recommended transfer!`
                      : ` You can move up to $${fmtMoney(remainingTransferAmt)} remaining surplus into savings!`}
                  </div>
                </div>
              )}

              {/* CORE INSTRUCTION: Savings Transfer Target Met OR Transfer Remaining Leftover */}
              <div
                style={{
                  background: savingsTargetMet
                    ? 'linear-gradient(135deg, rgba(16, 185, 129, 0.14) 0%, rgba(6, 182, 212, 0.1) 100%)'
                    : 'linear-gradient(135deg, rgba(99, 102, 241, 0.12) 0%, rgba(6, 182, 212, 0.1) 100%)',
                  border: savingsTargetMet
                    ? '1px solid rgba(16, 185, 129, 0.4)'
                    : '1px solid rgba(99, 102, 241, 0.35)',
                  borderRadius: '14px',
                  padding: '1.1rem 1.25rem',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem', marginBottom: '0.5rem' }}>
                  {savingsTargetMet ? (
                    <CheckCircle2 size={22} color="#10b981" />
                  ) : (
                    <PiggyBank size={22} color="#818cf8" />
                  )}
                  <div>
                    <h4 style={{ margin: 0, fontSize: '0.98rem', fontWeight: 700, color: 'var(--text-main)' }}>
                      {savingsTargetMet
                        ? 'Savings Transfer Target Covered — No Extra Transfer Needed!'
                        : excessIncomeAmt > 0
                          ? 'Transfer Budget Leftover & Excess Income to Savings'
                          : 'Transfer Leftover Budget to Savings'}
                    </h4>
                    <p style={{ margin: '0.15rem 0 0 0', fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                      {savingsTargetMet
                        ? `You already put $${fmtMoney(allocatedToSavings)} into Savings this month, meeting${cushionExcessAmt > 0 ? ` and exceeding (+$${fmtMoney(cushionExcessAmt)})` : ''} your $${fmtMoney(recommendedTransferAmt)} recommended transfer.`
                        : allocatedToSavings > 0
                          ? `You've allocated $${fmtMoney(allocatedToSavings)} so far toward your $${fmtMoney(recommendedTransferAmt)} recommended transfer — $${fmtMoney(remainingTransferAmt)} remains if you'd like to sweep the rest.`
                          : excessIncomeAmt > 0
                            ? 'Move both your unspent non-rollover categories and your extra income above projection into savings (or keep a portion as Buffer Money).'
                            : 'You came in under budget across non-rollover categories! Move this specific leftover into savings (or keep a portion as Buffer Money).'}
                    </p>
                  </div>
                </div>

                {/* Leftover breakdown by category */}
                {leftoverCats.length > 0 ? (
                  <div style={{ margin: '0.75rem 0', background: 'var(--bg-card)', borderRadius: '10px', border: '1px solid var(--border)', overflow: 'hidden' }}>
                    <div
                      style={{
                        padding: '0.55rem 0.85rem',
                        background: 'var(--bg-panel)',
                        borderBottom: '1px solid var(--border)',
                        fontSize: '0.75rem',
                        fontWeight: 600,
                        color: 'var(--text-muted)',
                        display: 'flex',
                        justifyContent: 'space-between',
                      }}
                    >
                      <span>CATEGORY</span>
                      <span>UNSPENT LEFTOVER</span>
                    </div>
                    {leftoverCats.map((c) => (
                      <div
                        key={c.category}
                        style={{
                          padding: '0.6rem 0.85rem',
                          borderBottom: '1px solid var(--border)',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          fontSize: '0.84rem',
                        }}
                      >
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                          <span
                            style={{
                              width: '8px',
                              height: '8px',
                              borderRadius: '50%',
                              background: c.color || '#6366f1',
                            }}
                          />
                          <span style={{ fontWeight: 500 }}>{c.category}</span>
                          <span style={{ fontSize: '0.74rem', color: 'var(--text-muted)' }}>
                            (${fmtMoney(c.spent)} of ${fmtMoney(c.monthly_limit)})
                          </span>
                        </div>
                        <div style={{ fontWeight: 700, color: '#10b981' }}>
                          +${fmtMoney(c.leftover)}
                        </div>
                      </div>
                    ))}
                    <div
                      style={{
                        padding: '0.65rem 0.85rem',
                        background: 'var(--bg-panel)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: '0.35rem',
                        fontSize: '0.86rem',
                      }}
                    >
                      {excessIncomeAmt > 0 && (
                        <>
                          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                            <span>Non-Rollover Category Leftover:</span>
                            <span>+${fmtMoney(leftoverAmt)}</span>
                          </div>
                          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: '#10b981', fontWeight: 600 }}>
                            <span>Excess Income Above Projected:</span>
                            <span>+${fmtMoney(excessIncomeAmt)}</span>
                          </div>
                        </>
                      )}
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontWeight: 700, fontSize: '0.86rem' }}>
                        <span>{excessIncomeAmt > 0 ? 'Total Recommended Savings Transfer:' : 'Total Non-Rollover Leftover:'}</span>
                        <span style={{ color: '#818cf8', fontSize: '0.98rem' }}>${fmtMoney(recommendedTransferAmt)}</span>
                      </div>
                      {allocatedToSavings > 0 && (
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontWeight: 700, fontSize: '0.84rem', color: '#10b981' }}>
                          <span>Already Allocated to Savings:</span>
                          <span>${fmtMoney(allocatedToSavings)}</span>
                        </div>
                      )}
                      {allocatedToSavings > 0 && (
                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontWeight: 800, fontSize: '0.88rem', borderTop: '1px solid var(--border)', paddingTop: '0.35rem', marginTop: '0.1rem' }}>
                          <span>{savingsTargetMet ? 'Remaining Transfer Needed:' : 'Remaining Recommended Transfer:'}</span>
                          <span style={{ color: savingsTargetMet ? '#10b981' : '#818cf8', fontSize: '1.02rem' }}>
                            {savingsTargetMet ? '$0.00 ✓ Covered!' : `$${fmtMoney(remainingTransferAmt)}`}
                          </span>
                        </div>
                      )}
                    </div>
                  </div>
                ) : excessIncomeAmt > 0 ? (
                  <div style={{ margin: '0.75rem 0', padding: '0.75rem 0.85rem', background: 'var(--bg-card)', borderRadius: '10px', border: '1px solid var(--border)', display: 'flex', flexDirection: 'column', gap: '0.35rem', fontSize: '0.86rem' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                      <span style={{ color: '#10b981' }}>Excess Income Above Projected:</span>
                      <span style={{ color: '#818cf8', fontSize: '1rem' }}>${fmtMoney(excessIncomeAmt)}</span>
                    </div>
                    {allocatedToSavings > 0 && (
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700, color: '#10b981', fontSize: '0.84rem' }}>
                        <span>Already Allocated to Savings:</span>
                        <span>${fmtMoney(allocatedToSavings)} {savingsTargetMet ? '(✓ Covered)' : `($${fmtMoney(remainingTransferAmt)} remaining)`}</span>
                      </div>
                    )}
                  </div>
                ) : (
                  <div style={{ margin: '0.75rem 0', padding: '0.75rem', background: 'var(--bg-card)', borderRadius: '8px', fontSize: '0.82rem', color: 'var(--text-muted)' }}>
                    All non-rollover categories were fully utilized this month.
                  </div>
                )}

                {/* Rollover Callout Note */}
                {rolloverCats.length > 0 && (
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      gap: '0.5rem',
                      fontSize: '0.78rem',
                      color: 'var(--text-muted)',
                      margin: '0.5rem 0 0.85rem 0',
                    }}
                  >
                    <Info size={14} style={{ flexShrink: 0, marginTop: '2px', color: '#06b6d4' }} />
                    <div>
                      <strong>Rollover categories excluded:</strong> Unused amounts in{' '}
                      {rolloverCats.map((r) => r.category).join(', ')} carry forward automatically into next month and
                      are not included in this savings transfer.
                    </div>
                  </div>
                )}

                {savingsGoalCats.length > 0 && (
                  <div
                    style={{
                      marginTop: '0.6rem',
                      padding: '0.7rem 0.9rem',
                      borderRadius: '10px',
                      background: 'rgba(16, 185, 129, 0.12)',
                      border: '1px solid rgba(16, 185, 129, 0.35)',
                      fontSize: '0.8rem',
                      color: 'var(--text-main)',
                    }}
                  >
                    {savingsGoalCats.map((sg) => (
                      <div key={sg.category} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                        <span>
                          <strong>{sg.category} Allocation:</strong> Put{' '}
                          <strong style={{ color: '#10b981' }}>${fmtMoney(sg.contributed)}</strong> into savings (Target: ${fmtMoney(sg.monthly_limit)})
                        </span>
                        {sg.is_exceeded && (
                          <span className="pill pill-green" style={{ fontSize: '0.7rem', fontWeight: 700 }}>
                            🎉 Exceeded goal by +${fmtMoney(sg.exceeded_by)}!
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Allocated Savings vs. Buffer Money Breakdown */}
              <div
                style={{
                  background: 'var(--bg-panel)',
                  border: '1px solid var(--border)',
                  borderRadius: '14px',
                  padding: '1rem 1.15rem',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '0.75rem',
                }}
              >
                <div>
                  <h4 style={{ margin: 0, fontSize: '0.94rem', fontWeight: 700, color: 'var(--text-main)' }}>
                    What Counts on Close & Recap: Allocated Savings vs. Buffer Money
                  </h4>
                  <p style={{ margin: '0.2rem 0 0 0', fontSize: '0.78rem', color: 'var(--text-muted)', lineHeight: 1.4 }}>
                    Keeping a checking cushion is wise! Only amounts categorized under <strong>Savings</strong> count as allocated savings — any remaining unspent inflow stays recorded as <strong>Buffer Money</strong>.
                  </p>
                </div>

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
                    gap: '0.7rem',
                  }}
                >
                  <div
                    style={{
                      background: 'rgba(16, 185, 129, 0.1)',
                      border: '1px solid rgba(16, 185, 129, 0.35)',
                      borderRadius: '10px',
                      padding: '0.75rem 0.9rem',
                    }}
                  >
                    <div style={{ fontSize: '0.72rem', fontWeight: 700, textTransform: 'uppercase', color: '#10b981' }}>
                      Allocated to Savings
                    </div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#10b981', marginTop: '0.2rem' }}>
                      ${fmtMoney(allocatedToSavings)}
                    </div>
                    <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)', marginTop: '0.15rem' }}>
                      {allocatedSavingsRatePct}% of inflow • Counted as actual savings
                    </div>
                  </div>

                  <div
                    style={{
                      background: 'rgba(6, 182, 212, 0.08)',
                      border: '1px solid rgba(6, 182, 212, 0.3)',
                      borderRadius: '10px',
                      padding: '0.75rem 0.9rem',
                    }}
                  >
                    <div style={{ fontSize: '0.72rem', fontWeight: 700, textTransform: 'uppercase', color: '#06b6d4', display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                      <span>Buffer Money</span>
                      <InfoTip text={bufferTooltip} size={13} align="right" />
                    </div>
                    <div style={{ fontSize: '1.2rem', fontWeight: 800, color: '#06b6d4', marginTop: '0.2rem' }}>
                      ${fmtMoney(bufferMoney)}
                    </div>
                    <div style={{ fontSize: '0.74rem', color: 'var(--text-muted)', marginTop: '0.15rem' }}>
                      Checking surplus • Not allocated to savings
                    </div>
                  </div>
                </div>

                {cushionExcessAmt > 0 && (
                  <div
                    style={{
                      background: 'rgba(245, 158, 11, 0.12)',
                      border: '1px solid rgba(245, 158, 11, 0.4)',
                      borderRadius: '10px',
                      padding: '0.65rem 0.85rem',
                      fontSize: '0.8rem',
                      color: 'var(--text-main)',
                      display: 'flex',
                      alignItems: 'center',
                      gap: '0.5rem',
                    }}
                  >
                    <span style={{ fontSize: '1.1rem' }}>🛋️</span>
                    <div>
                      <strong>Change under the cushions:</strong> You put{' '}
                      <strong style={{ color: '#10b981' }}>${fmtMoney(cushionExcessAmt)}</strong> more into Savings
                      than your <strong>${fmtMoney(recommendedTransferAmt)}</strong> Total Recommended Savings Transfer!
                    </div>
                  </div>
                )}
              </div>

              {/* Month-End Tasks Checklist */}
              <div>
                <h4 style={{ margin: '0 0 0.5rem 0', fontSize: '0.92rem', fontWeight: 700, color: 'var(--text-main)' }}>
                  Month-End Tasks Checklist
                </h4>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                  {status?.tasks?.map((task) => {
                    const isDone = task.status === 'completed';
                    const isInfo = task.status === 'info';
                    return (
                      <div
                        key={task.id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: '0.75rem',
                          padding: '0.65rem 0.85rem',
                          background: 'var(--bg-panel)',
                          border: '1px solid var(--border)',
                          borderRadius: '8px',
                          fontSize: '0.84rem',
                        }}
                      >
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem' }}>
                          {isDone ? (
                            <CheckCircle2 size={17} color="#10b981" style={{ flexShrink: 0 }} />
                          ) : isInfo ? (
                            <Clock size={17} color="#06b6d4" style={{ flexShrink: 0 }} />
                          ) : (
                            <AlertTriangle size={17} color="#f59e0b" style={{ flexShrink: 0 }} />
                          )}
                          <div>
                            <div style={{ fontWeight: 600, color: 'var(--text-main)' }}>
                              {task.title}
                            </div>
                            <div style={{ fontSize: '0.76rem', color: 'var(--text-muted)' }}>
                              {task.details}
                            </div>
                          </div>
                        </div>
                        <span
                          className={`badge ${isDone ? 'badge-success' : isInfo ? 'badge-info' : 'badge-warning'}`}
                        >
                          {isDone ? 'Complete' : isInfo ? 'Bank Pending' : 'Action Needed'}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* Notes */}
              {!isClosed && (
                <div>
                  <label style={{ fontSize: '0.78rem', fontWeight: 600, color: 'var(--text-muted)', display: 'block', marginBottom: '0.35rem' }}>
                    Month-End Reflection & Notes (Optional)
                  </label>
                  <input
                    type="text"
                    className="input"
                    placeholder="e.g., Vacation month, holiday shopping, or new appliance purchase..."
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    style={{ width: '100%', fontSize: '0.84rem' }}
                  />
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="finance-modal-footer" style={{ padding: '0.9rem 1.25rem' }}>
          <button className="btn btn-secondary" onClick={onClose} disabled={closing}>
            Close
          </button>
          {isClosed ? (
            <button
              className="btn btn-primary"
              onClick={() => {
                if (onViewRecap) onViewRecap(selectedMonth);
                onClose();
              }}
              style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}
            >
              <Sparkles size={16} />
              View {status?.month_label || selectedMonth} Recap 🎉
            </button>
          ) : (
            <div style={{ display: 'flex', gap: '0.5rem' }}>
              <button
                className="btn btn-secondary"
                onClick={() => {
                  if (onViewRecap) onViewRecap(selectedMonth);
                }}
                title="Preview recap before closing"
              >
                Preview Recap
              </button>
              <button
                className="btn btn-primary"
                onClick={handleCloseMonth}
                disabled={closing}
                style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}
              >
                <Sparkles size={16} />
                {closing ? 'Closing Month...' : `Close Month & View Recap 🎉`}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

