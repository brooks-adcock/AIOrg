import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { useState } from 'react'

import { Button, Card, CardHeader, TextInput } from '../components/ui/primitives'
import {
  updateSignupSettings,
  type SignupSettingsResponse,
  type StatusBanner,
} from '../lib/api'
import { formatNumber, reasonValid } from '../lib/format'

export function SignupSettingsCard({
  staffEmail,
  signupSettings,
  isLoading,
  error,
  onBanner,
}: {
  staffEmail: string
  signupSettings: SignupSettingsResponse | undefined
  isLoading: boolean
  error: Error | null
  onBanner: (b: StatusBanner) => void
}) {
  const queryClient = useQueryClient()
  const [editedDefaultTokens, setEditedDefaultTokens] = useState<string | null>(null)
  const [editedAllowSelfSignup, setEditedAllowSelfSignup] = useState<boolean | null>(null)
  const [signupReason, setSignupReason] = useState('')

  const mutation = useMutation({
    mutationFn: (payload: {
      default_starter_tokens?: number
      allow_self_signup?: boolean
      reason: string
    }) => updateSignupSettings(staffEmail, payload),
    onSuccess: () => {
      setEditedDefaultTokens(null)
      setEditedAllowSelfSignup(null)
      setSignupReason('')
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'signup-settings'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
      onBanner({ kind: 'success', message: 'Signup and starter credit settings saved.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const defaultStarterTokensDisplay =
    editedDefaultTokens ??
    (signupSettings?.default_starter_tokens != null
      ? String(signupSettings.default_starter_tokens)
      : '')
  const allowSelfSignupDisplay =
    editedAllowSelfSignup ?? signupSettings?.allow_self_signup ?? false
  const signupModeLabel = allowSelfSignupDisplay
    ? 'Self-Signup Enabled'
    : 'Early Access — Self-Signup Disabled'
  const parsedDefaultStarterTokens = Number(defaultStarterTokensDisplay)
  const canSave =
    reasonValid(signupReason) &&
    defaultStarterTokensDisplay.trim() !== '' &&
    Number.isFinite(parsedDefaultStarterTokens) &&
    parsedDefaultStarterTokens >= 0 &&
    !mutation.isPending

  return (
    <Card data-testid="backoffice-signup-settings-card">
      <CardHeader
        title="Onboarding & Starter Credit Settings"
        description={
          isLoading
            ? 'Loading signup settings…'
            : `Default starter tokens: ${signupSettings ? formatNumber(signupSettings.default_starter_tokens, 0) : '—'} · ${signupModeLabel}`
        }
      />
      <div className="space-y-3 p-4">
        {error ? (
          <div className="text-sm text-destructive">{error.message}</div>
        ) : (
          <>
            <div>
              <label className="mb-1 block text-xs text-muted-foreground">
                Default starter tokens (AIOrg)
              </label>
              <TextInput
                data-testid="signup-default-tokens-input"
                type="number"
                min="0"
                step="1"
                value={defaultStarterTokensDisplay}
                onChange={(e) => setEditedDefaultTokens(e.target.value)}
              />
            </div>
            <label className="flex cursor-pointer items-start gap-2 text-sm text-foreground">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 rounded border border-input"
                data-testid="signup-allow-self-signup-checkbox"
                checked={allowSelfSignupDisplay}
                onChange={(e) => setEditedAllowSelfSignup(e.target.checked)}
              />
              <span>
                Allow self-service tenant signup
                <span className="mt-0.5 block text-xs text-muted-foreground">
                  {signupModeLabel}
                </span>
              </span>
            </label>
            <div>
              <label className="mb-1 block text-xs text-muted-foreground">
                Audit reason (required)
              </label>
              <TextInput
                data-testid="signup-settings-reason-input"
                placeholder="Reason for signup settings change"
                value={signupReason}
                onChange={(e) => setSignupReason(e.target.value)}
              />
            </div>
            <Button
              type="button"
              data-testid="save-signup-settings-btn"
              disabled={!canSave}
              onClick={() =>
                mutation.mutate({
                  default_starter_tokens: parsedDefaultStarterTokens,
                  allow_self_signup: allowSelfSignupDisplay,
                  reason: signupReason.trim(),
                })
              }
            >
              {mutation.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
              Save Settings
            </Button>
          </>
        )}
      </div>
    </Card>
  )
}
