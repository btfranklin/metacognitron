import { icon } from './dom';

export const shell = `
<header class="topbar">
  <div class="topbar-left"><img class="brand-mark" src="/favicon.svg" alt=""><span class="topbar-title">Metacognitron</span></div>
  <nav class="scene-modes" aria-label="Workbench views">
    <button id="evidence-orbit" aria-pressed="true">Orbit</button>
    <button id="history-toggle" data-action="history" aria-pressed="false">History</button>
  </nav>
  <div class="topbar-right">
    <span class="connection" id="connection"><span class="connection-dot"></span><span id="connection-text">Connecting</span></span>
    <button class="instrument" data-scene="rotation" aria-label="Automatic rotation" aria-pressed="true" title="Stop rotation">${icon('pause')}</button>
    <button class="instrument" popovertarget="team-menu" aria-label="Team" title="Team">${icon('nodes')}</button>
    <button class="instrument" popovertarget="settings-menu" aria-label="Settings" title="Settings">${icon('settings')}</button>
  </div>
</header>
<div id="team-menu" class="flyout" popover>
  <div class="rail-head">Agents <span id="agent-count"></span></div>
  <div class="agent-list" id="agent-list" role="listbox" aria-label="Select agent"></div>
  <button data-action="create-agent">${icon('plus')} New agent</button>
  <button data-action="create-team">${icon('nodes')} Create team</button>
  <button data-view="shared">${icon('grid')} Shared context</button>
</div>
<div id="settings-menu" class="flyout" popover>
  <button data-action="workspace">Workspace settings</button>
  <button data-action="summaries">Mission summaries</button>
  <button data-view="costs">Expenses</button>
  <button data-action="outcomes" aria-label="Action outcomes">Action outcomes</button>
  <span id="provider-state"></span><small id="footer-workspace"></small>
</div>
<div class="error-banner" id="error-banner" role="alert"><span id="error-text"></span><button class="dismiss-error" data-action="dismiss-error" aria-label="Dismiss error">${icon('close')}</button></div>
<main class="workbench" aria-label="Agent swarm workbench">
  <div class="observatory">
    <section class="scene-start" id="scene-start" aria-label="Start workbench" hidden>
      <div class="project-draft">
        <textarea id="first-task" rows="2" aria-label="Project task" placeholder="What should the agents work on?"></textarea>
        <p id="first-step"></p>
        <p id="provider-help" hidden>Set a provider key in <code>.env</code> and restart the workbench to run a task.</p>
      </div>
      <div class="scene-start-actions">
        <button class="button" data-action="create-team">${icon('nodes')} Create team</button>
        <button class="button secondary" data-action="create-agent">${icon('plus')} New agent</button>
        <button class="button secondary" data-action="workspace">${icon('settings')} Choose workspace</button>
      </div>
      <button class="button" id="review-task" data-action="task">${icon('edit')} Review task</button>
    </section>
    <div id="mission" hidden>
      <button id="mission-title" popovertarget="mission-list"><span></span><i aria-hidden="true">⌄</i></button>
      <span id="alerts"></span>
      <div id="progress"></div>
    </div>
    <div id="mission-list" class="flyout" popover></div>
    <section class="scene-panel" data-evidence-view="orbit" aria-label="Three-dimensional agent workspace">
      <div class="scene-instruments">
        <button class="instrument" data-scene="zoom-out" aria-label="Zoom out" title="Zoom out">${icon('zoom-out')}</button>
        <button class="instrument" data-scene="reset" aria-label="Reset camera" title="Reset camera">${icon('reset')}</button>
        <button class="instrument" data-scene="zoom-in" aria-label="Zoom in" title="Zoom in">${icon('zoom-in')}</button>
        <button class="instrument" data-action="toggle-inspector" aria-controls="agent-inspector" aria-label="Agent details" aria-pressed="true" title="Agent details">${icon('inspector')}</button>
      </div>
      <canvas class="scene-canvas" id="scene" tabindex="0" aria-label="Interactive 3D scene. Drag horizontally or use Left and Right arrow keys to rotate. Shift-drag to pan. Use the wheel to zoom."></canvas>
      <div class="scene-empty" id="scene-empty"><div class="scene-empty-card"><div class="scene-empty-title" id="scene-empty-title"></div><div id="fallback-agents"></div></div></div>
      <button id="evidence-focus" aria-pressed="false" disabled>Cross-section</button>
    </section>
    <section id="journal" aria-label="Mission journal">
      <div class="journal-heading">
        <button id="collapse" aria-expanded="true" aria-controls="journal-rows">Mission journal <span>⌄</span></button>
        <button data-action="history" aria-label="Expand mission journal" title="Open history">↗</button>
      </div>
      <div id="journal-rows"></div>
    </section>
  </div>
  <aside class="inspector" id="agent-inspector" aria-label="Agent details and activity"><div class="inspector-content" id="inspector"></div></aside>
</main>
<section id="history" aria-label="Mission history" hidden>
  <header><h1>History</h1>
    <select class="field" id="history-mission" aria-label="Mission"></select>
    <select class="field" id="history-agent" aria-label="Filter by agent"></select>
    <select class="field" id="history-filter" aria-label="Filter events">
      ${['Highlights','Work','Context','Team','Web','Status','All events'].map(s=>`<option>${s}</option>`).join('')}
    </select>
  </header>
  <div id="history-list"></div>
  <div role="status" id="history-status"></div><button class="button secondary" id="history-more" hidden>Earlier events</button>
</section>
<dialog class="dialog" id="dialog" aria-labelledby="dialog-title"><form class="dialog-form" id="dialog-form" method="dialog"><div id="dialog-content"></div></form></dialog>
`;
