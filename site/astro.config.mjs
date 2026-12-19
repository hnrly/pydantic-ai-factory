import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import mermaid from 'astro-mermaid';
import { unified } from '@astrojs/markdown-remark';
import docsLinks from './scripts/docs-links.mjs';
import { hnrlyDark, hnrlyLight } from './src/code-theme.mjs';

export default defineConfig({
  site: 'https://hnrly.github.io',
  base: '/pydantic-ai-factory',
  trailingSlash: 'always',
  vite: { resolve: { dedupe: ['@astrojs/starlight'] } },
  markdown: { processor: unified({ remarkPlugins: [docsLinks] }) },
  integrations: [
    // Diagrams are written as ```mermaid blocks and drawn in the browser, in both themes.
    mermaid({ autoTheme: true }),
    starlight({
      title: 'Pydantic AI Factory',
      description: 'Typed, durable AI factories that prove their work. Built on Pydantic AI.',
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/hnrly/pydantic-ai-factory' }],
      // hnrly look: tokens in src/styles/tokens.css, mapped in src/styles/hnrly.css, fonts as on hnrly.com.
      customCss: ['./src/styles/hnrly.css'],
      components: { Footer: './src/components/Footer.astro' },
      credits: false,
      expressiveCode: { themes: [hnrlyDark, hnrlyLight] },
      head: [
        { tag: 'link', attrs: { rel: 'preconnect', href: 'https://fonts.googleapis.com' } },
        { tag: 'link', attrs: { rel: 'preconnect', href: 'https://fonts.gstatic.com', crossorigin: true } },
        { tag: 'link', attrs: { rel: 'stylesheet', href: 'https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600&family=Geist+Mono:wght@400;500&display=swap' } },
        { tag: 'meta', attrs: { name: 'author', content: 'hnrly' } },
      ],
      markdown: { processedDirs: ['../docs'] },
      // One entry per page. A pull request that adds a page adds its entry here.
      sidebar: [
        { label: 'Start here', items: [{ label: 'Overview', slug: '' }, 'installation', 'getting-started', 'coding-agent-skills'] },
        { label: 'Concepts', items: ['factories', 'stations', 'agents', 'gates', 'approvals', 'goals', 'stores', 'runtime'] },
        {
          label: 'Methodologies',
          items: [
            { label: 'Overview', slug: 'methodologies' },
            'elephant-goldfish',
            'compartmentalized-review',
            'holdout-verification',
            'adversarial-refinement',
            'verification-before-completion',
            'compound-learning',
            'fresh-context-loop',
            { label: 'Software', items: ['inner-loop-validation', 'test-driven', 'spec-driven', 'systematic-debugging', 'code-simplification'] },
          ],
        },
        {
          label: 'Software factory',
          items: [
            { label: 'Overview', slug: 'software-factory' },
            'design-station',
            'build-station',
            'quality-station',
            'release-station',
            'packs',
          ],
        },
        {
          label: 'Guides',
          items: [
            'operating',
            'board',
            'board-access',
            'board-queue',
            'deploying',
            'triggers',
            'ofs',
            'observability',
            'security',
            'schema-migrations',
            'evals',
          ],
        },
        {
          label: 'Examples',
          items: [
            { label: 'Overview', slug: 'examples' },
            'examples/todo-list',
            'examples/bug-factory',
            'examples/feature-factory',
            'examples/spec-kit-factory',
            'examples/autonomous-fix-loop',
            'examples/software-factory-app',
            'examples/investment-memo-factory',
            'examples/incident-response-factory',
            'examples/content-engine-factory',
            'examples/support-escalation-factory',
            'examples/compliance-review',
          ],
        },
        {
          label: 'API reference',
          items: [
            { label: 'Overview', slug: 'api' },
            'api/pydantic-ai-factory',
            'api/pydantic-ai-factory-methodologies',
            'api/pydantic-ai-factory-serve',
            'api/pydantic-ai-factory-ofs',
            'api/pydantic-ai-factory-software',
            'api/pydantic-ai-factory-software-methodologies',
            'api/pydantic-ai-factory-evals',
          ],
        },
      ],
    }),
  ],
});
