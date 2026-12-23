/**
 * Puts every endless animation on the page on one slow clock.
 *
 * A spinner or pulsing dot starts when its element appears, so with several sessions running no two
 * of them are in the same phase, and the window is composited again at every display refresh for as
 * long as anything runs. Stepping them together lets all of them share about 15 frames a second.
 */
const TICK_MS = 1000 / 15;

export function shareAnimationClock(doc: Document = document) {
  doc.addEventListener('animationstart', event => {
    if (!(event.target instanceof Element)) return;
    // subtree also covers ::before and ::after, which report their element as the target
    for (const animation of event.target.getAnimations({ subtree: true })) {
      const timing = animation.effect?.getComputedTiming();
      if (!timing || timing.iterations !== Infinity || typeof timing.duration !== 'number') continue;
      if (animation.startTime === 0) continue; // already on the clock
      const steps = Math.max(1, Math.round(timing.duration / TICK_MS));
      animation.effect?.updateTiming({ easing: `steps(${steps})` });
      animation.startTime = 0;
    }
  });
}
