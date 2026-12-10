# AIOrg Product Requirements

## Organizational graph

The organizational graph is the primary way to explore the organization in AIOrg and a core product differentiator. It lets users see how their organization connects, including which contexts agents use and where their work flows next. The application also has a left-hand navigation menu.

- Contexts and specialist agents appear as first-class nodes on the same graph.
- Selecting a specialist node opens the editor for that specialist. Selecting a context opens the editor for that context.
- Users edit a node's connections in that node's editor. The editor presents the connection changes that the node supports. Some nodes may allow fewer changes than others.
- The inbound SDR illustrates the model. A visitor starts a live session from an embed, the specialist uses enablement context, and the resulting transcript becomes available for downstream work. A/B variants belong to the same specialist node.

### How work moves through the organization

1. **Bring in outside signals.** Input nodes are a kind of specialist node. They bring conversations, tickets, and other external signals into the graph. Examples include conversations from AIOrg's SDR, Gong calls, Google Meet meetings, and Zendesk tickets.
2. **Turn signals into shared context.** General-purpose agent nodes distill upstream contexts into focused downstream contexts. Product insights can feed a PRD. Insights about objections can also inform product marketing, which produces objection-handling guidance for the SDR and sales team.
3. **Propose work.** PRDs and other parts of the graph can surface action items with a priority and rationale. Depending on the workflow, a proposed action could go to a human for review and approval or proceed on autopilot where configured. The criteria for each path are open.
4. **Hand off engineering work.** The proposed model uses engineering connector nodes to pass work to external coding tools such as ChatGPT, Anthropic's coding tools, or Cursor. A Git connector identifies the target repository, such as one hosted on GitHub or GitLab. The handoff and where repository settings belong are open.
5. **Feed changes back into the organization.** Nodes react to changes in Git and use them to update product documentation, sales material, and support agents. These updates can inform future work. The execution graph must remain acyclic while allowing feedback over time. The rules that prevent automatic retriggering loops are open.

### Work for humans

A proposed **For Humans** item in the left-hand menu gathers work that needs human attention from across the graph. Role-based access determines which items each person can see and which nodes they can edit.

## Metering and billing

Metering has two product use cases to define after the graph discussion.

- **AIOrg usage and billing.** Define how AIOrg measures its own usage, how external vendors and Langfuse contribute, and what users see about usage and billing in the application.
- **Customer metering.** Define how customers can use AIOrg's metering capabilities for their own usage. Segmented metering streams are a candidate requirement to explore.
