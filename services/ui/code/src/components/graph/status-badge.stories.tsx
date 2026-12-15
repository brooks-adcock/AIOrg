import type { Meta, StoryObj } from '@storybook/react-vite'

import { StatusBadge } from '@/components/graph/status-badge'
import type { RunStatus } from '@/lib/graph-types'

const meta = {
  title: 'Graph/StatusBadge',
  component: StatusBadge,
  tags: ['autodocs'],
} satisfies Meta<typeof StatusBadge>

export default meta
type Story = StoryObj<typeof meta>

export const Running: Story = { args: { status: 'running' } }

const ALL: RunStatus[] = ['off', 'pending', 'running', 'succeeded', 'skipped', 'failed', 'blocked']

export const AllStatuses: Story = {
  args: { status: 'running' },
  render: () => (
    <div className="flex flex-wrap gap-2">
      {ALL.map((s) => (
        <StatusBadge key={s} status={s} />
      ))}
    </div>
  ),
}
