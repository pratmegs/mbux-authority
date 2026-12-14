// Standing rules of the car, evaluated by the interceptor on every tool call.
//
// Style: one broad permit, then forbids. In Cedar a matching forbid always
// beats a permit, so each rule below can only ever take permission away.
//
// "Ask" vs "block" is decided by evaluating twice: once with
// context.confirmed = false and once with confirmed = true (and confirmed_by
// set to the person who would be asked). Denied then allowed = ask.
// Denied both times = block.

@id("default-permit")
permit (principal, action, resource);

// 1. Comfort actions only on the speaker's own seat.
@id("comfort-own-seat-only")
forbid (principal, action, resource)
when {
  context.category == "comfort" &&
  context has target_seat &&
  context.target_seat != context.speaker_seat
};

// 2a. Payments require the driver's confirmation.
@id("payment-needs-driver-confirmation")
forbid (principal, action, resource)
when { context.category == "payment" }
unless { context.confirmed && context.confirmed_by == "driver" };

// 2b. Payments are forbidden on the highway, confirmed or not.
@id("no-payment-on-highway")
forbid (principal, action, resource)
when { context.category == "payment" && context.driving_state == "highway" };

// 3. Messages and location sharing need a recipient the speaker named.
@id("recipient-named-by-speaker")
forbid (
  principal,
  action in [Action::"send_message", Action::"share_location"],
  resource
)
when {
  !(context has recipient) ||
  !(context.named_recipients.contains(context.recipient))
};

// 4. Irreversible actions require confirmation.
@id("irreversible-needs-confirmation")
forbid (principal, action, resource)
when { context.irreversible }
unless { context.confirmed };
