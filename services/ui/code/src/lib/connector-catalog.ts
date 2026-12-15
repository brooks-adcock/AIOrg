/**
 * Canonical connector provider catalog for the node wizard and connection secrets.
 * Keep in sync with SUPPORTED_CONNECTOR_TYPES user-facing entries in services/api.
 */

export const CONNECTOR_PROVIDERS = [
  'salesforce',
  'zendesk',
  'gong',
  'jira',
  'notion',
  'github',
  'cursor',
  'zoom',
] as const

export type ConnectorProviderId = (typeof CONNECTOR_PROVIDERS)[number]

export type ConnectorDirection = 'pull' | 'push'

export type ConnectorBespokeField = {
  key: string
  label: string
  placeholder?: string
  type: 'text' | 'select' | 'number'
  options?: { value: string; label: string }[]
  defaultValue?: string | number
  helperText?: string
}

export type ConnectorProviderSpec = {
  id: ConnectorProviderId
  label: string
  description: string
  directions: readonly ConnectorDirection[]
  specialistDirections: readonly ConnectorDirection[]
  defaultDepartment: string
  fieldsByDirection: Partial<Record<ConnectorDirection, readonly ConnectorBespokeField[]>>
}

const POLL_SCHEDULE_FIELD: ConnectorBespokeField = {
  key: 'poll_schedule',
  label: 'Poll schedule',
  type: 'select',
  defaultValue: '1h',
  helperText: 'How often the connector ingests new data.',
  options: [
    { value: '15m', label: 'Every 15 minutes' },
    { value: '30m', label: 'Every 30 minutes' },
    { value: '1h', label: 'Every hour' },
    { value: '6h', label: 'Every 6 hours' },
    { value: '24h', label: 'Daily' },
  ],
}

export const CONNECTOR_CATALOG: readonly ConnectorProviderSpec[] = [
  {
    id: 'salesforce',
    label: 'Salesforce',
    description: 'CRM accounts, opportunities, and outbound sync to Salesforce objects.',
    directions: ['pull', 'push'],
    specialistDirections: ['pull'],
    defaultDepartment: 'sales',
    fieldsByDirection: {
      pull: [
        {
          key: 'object_scope',
          label: 'Object scope',
          type: 'select',
          defaultValue: 'accounts_opportunities',
          options: [
            { value: 'accounts_opportunities', label: 'Accounts & Opportunities' },
            { value: 'accounts', label: 'Accounts only' },
            { value: 'opportunities', label: 'Opportunities only' },
            { value: 'leads', label: 'Leads' },
          ],
        },
        POLL_SCHEDULE_FIELD,
      ],
      push: [
        {
          key: 'instance_url',
          label: 'Instance URL',
          type: 'text',
          placeholder: 'https://yourorg.my.salesforce.com',
          helperText: 'Production or sandbox My Domain base URL.',
        },
        {
          key: 'sync_mode',
          label: 'Sync mode',
          type: 'select',
          defaultValue: 'upsert',
          options: [
            { value: 'upsert', label: 'Upsert (match by external id)' },
            { value: 'create_only', label: 'Create only' },
            { value: 'update_only', label: 'Update only' },
          ],
        },
      ],
    },
  },
  {
    id: 'zendesk',
    label: 'Zendesk',
    description: 'Support tickets and ticket updates via Zendesk Support.',
    directions: ['pull', 'push'],
    specialistDirections: [],
    defaultDepartment: 'cx',
    fieldsByDirection: {
      pull: [
        {
          key: 'subdomain',
          label: 'Subdomain',
          type: 'text',
          placeholder: 'yourcompany',
          helperText: 'Zendesk subdomain (yourcompany.zendesk.com).',
        },
        {
          key: 'ticket_queue',
          label: 'Ticket queue or view',
          type: 'text',
          placeholder: 'Open priority queue',
        },
        {
          key: 'tag_filter',
          label: 'Tag filter (optional)',
          type: 'text',
          placeholder: 'escalated,ai-handoff',
        },
        POLL_SCHEDULE_FIELD,
      ],
      push: [
        {
          key: 'subdomain',
          label: 'Subdomain',
          type: 'text',
          placeholder: 'yourcompany',
        },
        {
          key: 'ticket_queue',
          label: 'Default ticket queue',
          type: 'text',
          placeholder: 'Tier 1 support',
        },
        {
          key: 'tag_filter',
          label: 'Tags to apply (optional)',
          type: 'text',
          placeholder: 'from-aiorg',
        },
      ],
    },
  },
  {
    id: 'gong',
    label: 'Gong',
    description: 'Conversation intelligence: calls and meeting metadata from Gong.',
    directions: ['pull'],
    specialistDirections: ['pull'],
    defaultDepartment: 'sales',
    fieldsByDirection: {
      pull: [
        {
          key: 'workspace_id',
          label: 'Workspace',
          type: 'text',
          placeholder: 'Primary sales workspace',
          helperText: 'Gong workspace name or id to scope ingestion.',
        },
        {
          key: 'call_filter',
          label: 'Call filter',
          type: 'text',
          placeholder: 'team:AEs stage:discovery',
          helperText: 'Optional filter expression for which calls to sync.',
        },
        POLL_SCHEDULE_FIELD,
      ],
    },
  },
  {
    id: 'jira',
    label: 'Jira',
    description: 'Issues and work items from Jira Software or Jira Service Management.',
    directions: ['pull', 'push'],
    specialistDirections: [],
    defaultDepartment: 'product',
    fieldsByDirection: {
      pull: [
        {
          key: 'project_key',
          label: 'Project key',
          type: 'text',
          placeholder: 'PROD',
        },
        {
          key: 'issue_types',
          label: 'Issue types',
          type: 'text',
          placeholder: 'Story,Bug,Task',
          helperText: 'Comma-separated issue type names to include.',
        },
        POLL_SCHEDULE_FIELD,
      ],
      push: [
        {
          key: 'project_key',
          label: 'Project key',
          type: 'text',
          placeholder: 'PROD',
        },
        {
          key: 'issue_types',
          label: 'Issue types to create',
          type: 'text',
          placeholder: 'Story',
        },
      ],
    },
  },
  {
    id: 'notion',
    label: 'Notion',
    description: 'Pages and databases from a Notion workspace.',
    directions: ['pull', 'push'],
    specialistDirections: [],
    defaultDepartment: 'product',
    fieldsByDirection: {
      pull: [
        {
          key: 'workspace_name',
          label: 'Workspace',
          type: 'text',
          placeholder: 'Product wiki',
        },
        {
          key: 'parent_page_id',
          label: 'Parent page ID',
          type: 'text',
          placeholder: 'xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx',
          helperText: 'Root page or database id to scope pulls.',
        },
        POLL_SCHEDULE_FIELD,
      ],
      push: [
        {
          key: 'workspace_name',
          label: 'Workspace',
          type: 'text',
          placeholder: 'Product wiki',
        },
        {
          key: 'parent_page_id',
          label: 'Parent page ID',
          type: 'text',
          placeholder: 'xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx',
          helperText: 'Destination page or database for writes.',
        },
      ],
    },
  },
  {
    id: 'github',
    label: 'GitHub',
    description: 'Repository activity: commits, pull requests, and issues.',
    directions: ['pull'],
    specialistDirections: [],
    defaultDepartment: 'engineering',
    fieldsByDirection: {
      pull: [
        {
          key: 'owner',
          label: 'Owner',
          type: 'text',
          placeholder: 'org-or-user',
        },
        {
          key: 'repo',
          label: 'Repository',
          type: 'text',
          placeholder: 'aiorg-platform',
        },
        {
          key: 'branch',
          label: 'Branch',
          type: 'text',
          placeholder: 'main',
          defaultValue: 'main',
        },
        POLL_SCHEDULE_FIELD,
      ],
    },
  },
  {
    id: 'cursor',
    label: 'Cursor',
    description: 'Push automation and agent runs to a target repository via Cursor.',
    directions: ['push'],
    specialistDirections: [],
    defaultDepartment: 'engineering',
    fieldsByDirection: {
      push: [
        {
          key: 'target_repository',
          label: 'Target repository',
          type: 'text',
          placeholder: 'org/repo',
          helperText: 'GitHub repository slug for Cursor cloud agents.',
        },
        {
          key: 'branch_policy',
          label: 'Branch policy',
          type: 'select',
          defaultValue: 'feature_branch',
          options: [
            { value: 'feature_branch', label: 'Create feature branch per run' },
            { value: 'fixed_branch', label: 'Push to fixed branch' },
            { value: 'pr_only', label: 'Open PR only (no direct push)' },
          ],
        },
      ],
    },
  },
  {
    id: 'zoom',
    label: 'Zoom',
    description: 'Meeting recordings and metadata from Zoom.',
    directions: ['pull'],
    specialistDirections: ['pull'],
    defaultDepartment: 'operations',
    fieldsByDirection: {
      pull: [
        {
          key: 'meeting_scope',
          label: 'Meeting scope',
          type: 'select',
          defaultValue: 'recorded_all',
          options: [
            { value: 'recorded_all', label: 'All recorded meetings' },
            { value: 'user_recordings', label: 'Specific users’ recordings' },
            { value: 'upcoming', label: 'Upcoming scheduled meetings' },
          ],
        },
        {
          key: 'user_ids',
          label: 'User emails or ids (optional)',
          type: 'text',
          placeholder: 'ae@company.com,sales-lead@company.com',
          helperText: 'Used when scope is limited to specific hosts.',
        },
        POLL_SCHEDULE_FIELD,
      ],
    },
  },
] as const

export const CONNECTOR_LABEL: Record<string, string> = Object.fromEntries(
  CONNECTOR_CATALOG.map((spec) => [spec.id, spec.label]),
)

export function getConnectorProvider(
  id: string | null | undefined,
): ConnectorProviderSpec | undefined {
  if (!id) return undefined
  return CONNECTOR_CATALOG.find((spec) => spec.id === id)
}

export function isSpecialistConnector(
  providerId: ConnectorProviderId,
  direction: ConnectorDirection,
): boolean {
  const spec = getConnectorProvider(providerId)
  if (!spec) return false
  return spec.specialistDirections.includes(direction)
}

export function connectorLabel(type: string): string {
  return CONNECTOR_LABEL[type] ?? type
}