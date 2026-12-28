import { Loader2Icon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { personaSignInLabel, type DevPersona } from '@/lib/dev-auth'

export function CenteredLoading({ label }: { label: string }) {
  return (
    <div
      className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-background text-foreground"
      role="status"
    >
      <Loader2Icon className="size-8 animate-spin text-muted-foreground" />
      <p className="text-sm text-muted-foreground">{label}</p>
    </div>
  )
}

export function DevSignInCard({
  personas,
  onSignIn,
}: {
  personas: DevPersona[]
  onSignIn: (persona: DevPersona) => void
}) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background p-4">
      <Card className="w-full max-w-md" data-testid="local-signin-card">
        <CardHeader>
          <CardTitle>Local sign-in</CardTitle>
          <CardDescription>
            Choose a development persona to continue in dev bypass mode.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {personas.map((persona) => (
            <Button
              key={persona.user_id}
              type="button"
              variant="secondary"
              className="justify-start"
              data-testid={`signin-persona-${persona.user_id}`}
              onClick={() => onSignIn(persona)}
            >
              {personaSignInLabel(persona)}
            </Button>
          ))}
        </CardContent>
      </Card>
    </div>
  )
}

export function Auth0SignInCard({ onSignIn }: { onSignIn: () => void }) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>Sign in</CardTitle>
          <CardDescription>
            Sign in with your organization account to continue.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Button type="button" className="w-full" onClick={onSignIn}>
            Sign in
          </Button>
        </CardContent>
      </Card>
    </div>
  )
}
