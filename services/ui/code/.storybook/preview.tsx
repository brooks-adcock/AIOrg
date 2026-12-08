import { definePreview } from '@storybook/react-vite'
import addonA11y from '@storybook/addon-a11y'
import addonDocs from '@storybook/addon-docs'
import type { Decorator } from '@storybook/react-vite'

import '../src/index.css'

/**
 * Dark-first gallery, matching the app. The `theme` toolbar toggle adds/removes
 * `.dark` on the preview root so stories render both themes from tokens.
 */
const withTheme: Decorator = (Story, context) => {
  const theme = context.globals.theme ?? 'dark'
  return (
    <div className={theme === 'dark' ? 'dark' : ''}>
      <div className="bg-background text-foreground p-6">
        <Story />
      </div>
    </div>
  )
}

export default definePreview({
  addons: [addonA11y(), addonDocs()],
  decorators: [withTheme],
  globalTypes: {
    theme: {
      description: 'Color theme',
      defaultValue: 'dark',
      toolbar: {
        icon: 'circlehollow',
        items: [
          { value: 'dark', title: 'Dark' },
          { value: 'light', title: 'Light' },
        ],
        dynamicTitle: true,
      },
    },
  },
  parameters: {
    backgrounds: { disable: true },
    controls: {
      matchers: {
        color: /(background|color)$/i,
        date: /Date$/i,
      },
    },
  },
})
