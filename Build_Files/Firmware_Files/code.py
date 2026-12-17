"""Sick Stick - Minecraft Java controller (December 17 test version).

For Adafruit KB2040 + MCP23017 and two analog joysticks.
Based on our November 4 working code and updated for the 10-switch handle.

TOMORROW:
1. Back up the old CIRCUITPY/code.py. Repair/verify wiring with USB unplugged.
2. Install this code.py with SEND_HID = False. Open Mu's serial console.
3. Keep both joysticks centered during startup calibration.
4. Press/release each switch, verify each direction and the red button.
5. Correct the settings below if needed. Only then set SEND_HID = True.
6. Save, center the sticks, release the buttons and open Minecraft Java.

Libraries in CIRCUITPY/lib:
  adafruit_mcp230xx, adafruit_bus_device, adafruit_hid
Use the library bundle matching the installed CircuitPython major version.

Not yet hardware-tested on our assembled 10-button controller.
"""

# ======================= SETTINGS - EDIT HERE ========================
# False = serial diagnostic only (no keyboard/mouse output).
# True = Minecraft, AFTER confirming the wiring and joystick directions.
SEND_HID = False

# MCP23017 connected through the KB2040 STEMMA QT cable.
MCP_ADDRESS = 0x20

# One row per PHYSICAL cap, numbered 1 through 10.
# Format: ("expander pin label", "Minecraft action").
# A/B labels refer to the EXPANDER, not the KB2040's analog pins.
# Reported wiring as of Dec 16; actions are provisional until a grip test.
# Edit either column to change the wiring or the control assignment.
BUTTON_MAP = (
    ("A5", "ATTACK"),       # 01 - left mouse / hold to mine
    ("A4", "USE"),          # 02 - right mouse / place or use
    ("B5", "JUMP"),         # 03 - Space
    ("A3", "SNEAK"),        # 04 - Left Shift
    ("A2", "SPRINT"),       # 05 - Left Ctrl
    ("B0", "INVENTORY"),    # 06 - E
    ("B1", "DROP"),         # 07 - Q
    ("B2", "HOTBAR_PREV"),  # 08 - scroll up once
    ("B3", "HOTBAR_NEXT"),  # 09 - scroll down once
    ("B4", "VIEW"),         # 10 - F5 camera perspective
)

# Original red base button: previously D2 = Escape/Pause.
# Confirm tomorrow. Set False if no longer connected.
USE_RED_BUTTON = True
RED_PIN = "D2"

# Top-stick click is NOT confirmed. Leave disabled until the pin is verified.
# If used later, set TOP_CLICK_PIN to the actual KB2040 pin, e.g. "D4".
TOP_CLICK_PIN = None
TOP_CLICK_ACTION = "PICK_BLOCK"

# Large joystick: keep original working axes/directions.
BOTTOM_X_PIN = "A0"
BOTTOM_Y_PIN = "A1"
BOTTOM_FLIP_X = False
BOTTOM_FLIP_Y = False

# Small joystick: A2/A3 are planned, not yet fully verified.
# Repair/test the loose wire FIRST. False disables camera HID output.
ENABLE_CAMERA = True
TOP_X_PIN = "A2"
TOP_Y_PIN = "A3"
TOP_SWAP_AXES = False
TOP_FLIP_X = False
TOP_FLIP_Y = False

# Tuning: increase deadzone for small stable drift; do not mask wiring faults.
MOVE_ENGAGE = 0.18       # original movement threshold
MOVE_RELEASE = 0.12      # smaller release threshold prevents flicker
CAMERA_DEADZONE = 0.18
CAMERA_MAX_STEP = 10     # lower = slower camera, higher = faster camera
SMOOTHING = 0.35        # higher = faster response; lower = smoother
AXIS_MIN = (0, 0, 0, 0) # optional measured raw minima: bottom X/Y, top X/Y
AXIS_MAX = (65535, 65535, 65535, 65535)
DEBOUNCE_SECONDS = 0.025
LOOP_SECONDS = 0.020
# ========================== END SETTINGS ============================

import time

ACTION_NAMES = (
    "ATTACK", "USE", "JUMP", "SNEAK", "SPRINT", "INVENTORY",
    "DROP", "HOTBAR_PREV", "HOTBAR_NEXT", "ESC", "VIEW",
    "PICK_BLOCK", "NONE",
)

# ---- Decode and validate the settings ----
def pin_number(label):
    if label is None:
        return None  # temporarily unmapped, diagnostic mode only
    if not isinstance(label, str) or len(label) != 2 or label[0] not in "AB" or label[1] not in "01234567":
        raise ValueError("Invalid expander pin label: " + str(label))
    return int(label[1]) + (8 if label[0] == "B" else 0)


BUTTON_PINS = tuple(pin_number(label) for label, action in BUTTON_MAP)
BUTTON_ACTIONS = tuple(action for label, action in BUTTON_MAP)


def pin_name(index):
    return ("A" if index < 8 else "B") + str(index % 8)


def validate_map(pins, actions, require_complete=False):
    if len(pins) != 10 or len(actions) != 10:
        raise ValueError("Need 10 button pin entries and 10 actions")
    used = []
    for pin, action in zip(pins, actions):
        if action not in ACTION_NAMES:
            raise ValueError("Unknown button action: " + str(action))
        if pin is None:
            if require_complete:
                raise ValueError("All 10 hardware pins must be mapped for game mode")
            continue
        if type(pin) is not int or not 0 <= pin <= 15:
            raise ValueError("Expander pin must be 0..15 or None")
        if pin in used:
            raise ValueError("Duplicate expander pin: " + pin_name(pin))
        used.append(pin)


# ---- Joystick scaling, deadzones and debounce ----
def clamp(value, low, high):
    return max(low, min(high, value))


def normalized(value, center, lo=0, hi=65535):
    if not lo < center < hi:
        return 0.0
    span = center - lo if value < center else hi - center
    return clamp((value - center) / span, -1.0, 1.0)


def axis_direction(value, previous, engage=MOVE_ENGAGE, release=MOVE_RELEASE):
    if value >= engage:
        return 1
    if value <= -engage:
        return -1
    if previous == 1 and value > release:
        return 1
    if previous == -1 and value < -release:
        return -1
    return 0


def movement_actions(x, y):
    actions = []
    if x < 0:
        actions.append("W")
    elif x > 0:
        actions.append("S")
    if y > 0:
        actions.append("A")
    elif y < 0:
        actions.append("D")
    return actions


def camera_amount(value, deadzone=CAMERA_DEADZONE, maximum=CAMERA_MAX_STEP):
    # Nonlinear response for finer movements close to center.
    strength = max(0.0, (abs(value) - deadzone) / (1.0 - deadzone))
    amount = maximum * strength ** 1.6
    return -amount if value < 0 else amount


def axis_healthy(center, low, high):
    # Conservative startup screen; not a substitute for a sweep test.
    return 4000 < center < 61535 and high - low <= 3000


class Debounced:
    def __init__(self, initial=0, now=0.0):
        self.stable = initial
        self.raw = initial
        self.changed = now

    def update(self, raw, now):
        if raw != self.raw:
            self.raw = raw
            self.changed = now
        if self.raw != self.stable and now - self.changed >= DEBOUNCE_SECONDS:
            self.stable = self.raw
            return True
        return False


class BankDebounce:
    def __init__(self, count, now=0.0):
        self.entries = [Debounced(0, now) for _ in range(count)]

    def update(self, mask, now):
        pressed = []
        released = []
        for i, entry in enumerate(self.entries):
            if entry.update((mask >> i) & 1, now):
                (pressed if entry.stable else released).append(i)
        stable = 0
        for i, entry in enumerate(self.entries):
            if entry.stable:
                stable |= 1 << i
        return stable, pressed, released


def read_axes(adcs):
    # Three readings per axis reduces isolated ADC noise.
    return [sum(a.value for _ in range(3)) // 3 for a in adcs]


def calibrate(adcs):
    print("Release both sticks. Keep them still for 2 seconds.")
    time.sleep(1.0)
    totals = [0, 0, 0, 0]
    lows = [65535] * 4
    highs = [0] * 4
    for _ in range(50):
        vals = read_axes(adcs)
        for i, v in enumerate(vals):
            totals[i] += v
            lows[i] = min(lows[i], v)
            highs[i] = max(highs[i], v)
        time.sleep(0.020)
    centers = [v // 50 for v in totals]
    healthy = [axis_healthy(centers[i], lows[i], highs[i]) and
               AXIS_MIN[i] < centers[i] < AXIS_MAX[i] for i in range(4)]
    for label, center, lo, hi, ok in zip(
            ("BOTTOM X", "BOTTOM Y", "TOP X", "TOP Y"),
            centers, lows, highs, healthy):
        print("{} rest={} range={}..{} noise={} {}".format(
            label, center, lo, hi, hi - lo, "OK" if ok else "CHECK WIRING/REST"))
    return centers, healthy


# ---- Hardware setup ----
def init_mcp(board):
    from adafruit_mcp230xx.mcp23017 import MCP23017
    i2c = board.STEMMA_I2C()
    # A scan must own the I2C lock; release it before creating the driver.
    while not i2c.try_lock():
        time.sleep(0.005)
    try:
        addresses = i2c.scan()
    finally:
        i2c.unlock()
    print("I2C found:", [hex(a) for a in addresses])
    if MCP_ADDRESS not in addresses:
        raise RuntimeError("MCP23017 not found at " + hex(MCP_ADDRESS))
    mcp = MCP23017(i2c, address=MCP_ADDRESS)
    # All 16 are inputs. Only use this for the intended switches-to-GND setup.
    # Configure whole register once; read the whole GPIO register each scan.
    mcp.iodir = 0xFFFF
    mcp.gppu = 0xFFFF
    return mcp


def build_direct_inputs(board, digitalio):
    inputs = []
    for enabled, name, action in (
            (USE_RED_BUTTON, RED_PIN, "ESC"),
            (TOP_CLICK_PIN is not None, TOP_CLICK_PIN, TOP_CLICK_ACTION)):
        if enabled:
            obj = digitalio.DigitalInOut(getattr(board, name))
            obj.switch_to_input(pull=digitalio.Pull.UP)
            inputs.append((name, action, obj))
    return inputs


def direct_mask(inputs):
    return sum((1 << i) for i, (_, _, obj) in enumerate(inputs) if not obj.value)


def label_button(index):
    for physical, pin in enumerate(BUTTON_PINS, 1):
        if pin == index:
            return "{} (button {:02d}: {})".format(pin_name(index), physical, BUTTON_ACTIONS[physical-1])
    return "{} (unmapped)".format(pin_name(index))


# ---- Diagnostic: serial only ----
def diagnostic(adcs, mcp, direct, centers):
    print("DIAGNOSTIC: no HID output. Press/release each numbered cap one at a time.")
    print("Reported pin labels, cap numbers, actions and unmapped pins will be printed.")
    print("Push bottom joystick up/left/down/right; expect W/A/S/D.")
    print("Push top joystick right/down; expect positive X/Y (flip or swap if needed).")
    bank = BankDebounce(16, time.monotonic())
    onboard = BankDebounce(len(direct), time.monotonic())
    last_print = 0
    last_mask = None
    errors = 0
    last_error_print = -10
    while True:
        now = time.monotonic()
        if mcp is not None:
            try:
                mask = (~mcp.gpio) & 0xFFFF
                stable, pressed, released = bank.update(mask, now)
                for i in pressed:
                    print("PRESS  " + label_button(i))
                for i in released:
                    print("RELEASE " + label_button(i))
                if stable and stable != last_mask:
                    print("Held:", [pin_name(i) for i in range(16) if stable & (1 << i)])
                last_mask = stable
                errors = 0
            except OSError as exc:
                errors += 1
                if now - last_error_print >= 1:
                    print("Expander read failed:", exc)
                    last_error_print = now
                if errors >= 10:
                    print("Expander disabled for this run. Check wiring and reset.")
                    mcp = None
        _, pressed, released = onboard.update(direct_mask(direct), now)
        for i in pressed:
            print("PRESS direct", direct[i][0], direct[i][1])
        for i in released:
            print("RELEASE direct", direct[i][0], direct[i][1])
        if now - last_print >= 0.65:
            vals = read_axes(adcs)
            axes = [normalized(vals[i], centers[i], AXIS_MIN[i], AXIS_MAX[i])
                    for i in range(4)]
            bx = -axes[0] if BOTTOM_FLIP_X else axes[0]
            by = -axes[1] if BOTTOM_FLIP_Y else axes[1]
            tx, ty = (axes[3], axes[2]) if TOP_SWAP_AXES else (axes[2], axes[3])
            tx = -tx if TOP_FLIP_X else tx
            ty = -ty if TOP_FLIP_Y else ty
            print("WASD:", movement_actions(axis_direction(bx, 0), axis_direction(by, 0)),
                  "| camera X/Y:", round(tx, 2), round(ty, 2),
                  "| raw bottom:", vals[:2], "| raw top:", vals[2:])
            last_print = now
        time.sleep(LOOP_SECONDS)


def split_actions(mask, direct_stable, direct):
    actions = []
    for i, pin in enumerate(BUTTON_PINS):
        if pin is not None and mask & (1 << pin):
            actions.append(BUTTON_ACTIONS[i])
    for i, (_, action, _) in enumerate(direct):
        if direct_stable & (1 << i):
            actions.append(action)
    return actions


# ---- Minecraft controls / USB keyboard and mouse ----
def game(adcs, mcp, direct, centers, healthy):
    import usb_hid
    from adafruit_hid.keyboard import Keyboard
    from adafruit_hid.keycode import Keycode
    from adafruit_hid.mouse import Mouse
    kbd = Keyboard(usb_hid.devices)
    mouse = Mouse(usb_hid.devices)
    keymap = {
        "W": Keycode.W, "A": Keycode.A, "S": Keycode.S, "D": Keycode.D,
        "JUMP": Keycode.SPACE, "SNEAK": Keycode.LEFT_SHIFT,
        "SPRINT": Keycode.LEFT_CONTROL, "INVENTORY": Keycode.E,
        "DROP": Keycode.Q, "ESC": Keycode.ESCAPE, "VIEW": Keycode.F5,
    }
    mousemap = {"ATTACK": Mouse.LEFT_BUTTON, "USE": Mouse.RIGHT_BUTTON,
                "PICK_BLOCK": Mouse.MIDDLE_BUTTON}
    modifiers = (Keycode.LEFT_SHIFT, Keycode.LEFT_CONTROL)
    if not all(healthy[:2]):
        raise RuntimeError("Bottom stick failed rest calibration; use diagnostic")
    camera_ok = ENABLE_CAMERA and all(healthy[2:])
    if ENABLE_CAMERA and not camera_ok:
        print("Camera disabled: top stick failed startup calibration.")
    print("GAME mode: release all switches, center both sticks to arm.")
    print("Open Minecraft after arming; unplug USB or Ctrl+C in Mu to stop.")
    bank = BankDebounce(16, time.monotonic())
    onboard = BankDebounce(len(direct), time.monotonic())
    previous_actions = set()
    tap_end = {}
    tap_actions = ("INVENTORY", "DROP", "ESC", "VIEW", "PICK_BLOCK")
    active_keys = set()
    active_mouse = 0
    dir_x = dir_y = 0
    smooth = [0.0] * 4
    residual_x = residual_y = 0.0
    armed = False
    neutral_since = None
    # Send a release at start and on all exits, including serial KeyboardInterrupt.
    try:
        kbd.release_all()
        mouse.release_all()
        while True:
            now = time.monotonic()
            raw_mask = (~mcp.gpio) & 0xFFFF
            stable, _, _ = bank.update(raw_mask, now)
            direct_raw = direct_mask(direct)
            direct_stable, _, _ = onboard.update(direct_raw, now)
            vals = read_axes(adcs)
            axes = [normalized(vals[i], centers[i], AXIS_MIN[i], AXIS_MAX[i])
                    for i in range(4)]
            if not armed:
                neutral = (raw_mask == 0 and direct_raw == 0 and stable == 0
                           and direct_stable == 0 and
                           max(abs(axes[0]), abs(axes[1])) < MOVE_RELEASE and
                           (not camera_ok or max(abs(axes[2]), abs(axes[3])) < CAMERA_DEADZONE))
                if neutral:
                    if neutral_since is None:
                        neutral_since = now
                    elif now - neutral_since >= 0.6:
                        armed = True
                        print("Controller armed.")
                else:
                    neutral_since = None
                time.sleep(LOOP_SECONDS)
                continue

            for i in range(4):
                smooth[i] += SMOOTHING * (axes[i] - smooth[i])
            # Keep the original physical WASD orientation, not a new arbitrary one.
            bx = -smooth[0] if BOTTOM_FLIP_X else smooth[0]
            by = -smooth[1] if BOTTOM_FLIP_Y else smooth[1]
            dir_x = axis_direction(bx, dir_x)
            dir_y = axis_direction(by, dir_y)
            ordered = movement_actions(dir_x, dir_y) + split_actions(stable, direct_stable, direct)
            actions = set(ordered)
            rising = actions - previous_actions
            for action in tap_actions:
                if action in rising:
                    tap_end[action] = now + 0.080
            # Menu/view keys are pulses (no accidental repeated toggles from holding).
            ordered = [a for a in ordered if a not in tap_actions]
            ordered += [a for a in tap_actions if now < tap_end.get(a, 0)]
            # USB keyboard supports six ordinary keys plus modifier keys.
            # Movement ordered first, then numbered handle buttons; deduplicate.
            ordinary = []
            mods = []
            for action in ordered:
                key = keymap.get(action)
                if key is None:
                    continue
                target = mods if key in modifiers else ordinary
                if key not in target:
                    target.append(key)
            desired_keys = set(ordinary[:6] + mods)
            to_release = active_keys - desired_keys
            to_press = desired_keys - active_keys
            if to_release:
                kbd.release(*sorted(to_release))
            if to_press:
                kbd.press(*sorted(to_press))
            active_keys = desired_keys
            desired_mouse = 0
            for action, mask in mousemap.items():
                if action in ordered:
                    desired_mouse |= mask
            removed = active_mouse & ~desired_mouse
            added = desired_mouse & ~active_mouse
            if removed:
                mouse.release(removed)
            if added:
                mouse.press(added)
            active_mouse = desired_mouse
            # Minecraft defaults: wheel down advances, wheel up goes back.
            wheel = int("HOTBAR_PREV" in rising) - int("HOTBAR_NEXT" in rising)
            previous_actions = actions
            dx = dy = 0
            if camera_ok:
                tx, ty = (smooth[3], smooth[2]) if TOP_SWAP_AXES else (smooth[2], smooth[3])
                if TOP_FLIP_X:
                    tx = -tx
                if TOP_FLIP_Y:
                    ty = -ty
                # Fractional movement accumulation for slow fine control.
                # Clear on re-entering deadzone to avoid delayed drift.
                residual_x = 0.0 if abs(tx) <= CAMERA_DEADZONE else residual_x + camera_amount(tx)
                residual_y = 0.0 if abs(ty) <= CAMERA_DEADZONE else residual_y + camera_amount(ty)
                dx, dy = int(residual_x), int(residual_y)
                residual_x -= dx
                residual_y -= dy
            if dx or dy or wheel:
                mouse.move(x=dx, y=dy, wheel=wheel)
            time.sleep(LOOP_SECONDS)
    finally:
        try:
            kbd.release_all()
        finally:
            mouse.release_all()


def main():
    import board
    import analogio
    import digitalio
    mode = "game" if SEND_HID else "diagnostic"
    if TOP_CLICK_ACTION not in ACTION_NAMES:
        raise ValueError("Unknown TOP_CLICK_ACTION")
    validate_map(BUTTON_PINS, BUTTON_ACTIONS, SEND_HID)
    print("Sick Stick - December 17 controller test")
    print("Mode:", mode)
    adcs = [analogio.AnalogIn(getattr(board, name)) for name in
            (BOTTOM_X_PIN, BOTTOM_Y_PIN, TOP_X_PIN, TOP_Y_PIN)]
    direct = build_direct_inputs(board, digitalio)
    try:
        mcp = init_mcp(board)
    except (ImportError, OSError, RuntimeError) as exc:
        print("Expander unavailable:", exc)
        print("Verify 3.3V/common ground/QT cable and MCP230xx library.")
        if SEND_HID:
            raise
        mcp = None
    centers, healthy = calibrate(adcs)
    if not SEND_HID:
        diagnostic(adcs, mcp, direct, centers)
    else:
        game(adcs, mcp, direct, centers, healthy)


if __name__ == "__main__":
    main()
