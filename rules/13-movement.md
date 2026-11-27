# 13. Movement

A power may move land units with either the Move Formation In Clear action (1 CP) or the Move Formation Over Pass action (2 CPs). All land movement is restricted by the formation rules ([Section 5.1](05-military-units.md#51-leaders)). Land movement may trigger interception attempts by enemy formations. Enemy stacks are also allowed to try to avoid battle and withdraw into fortifications in response to Move actions.

## 13.1 Land Movement Procedure

The following restrictions limit the use of a Move action.

**Restrictions:**

- All land units and army leaders being moved must start the action in the same space and it must be permissible to move them in a single formation.
- Formations may always move into a space controlled by their power or into an independent space. A formation may only move into a space controlled by another power if either:
  - the active power is at war with the power controlling the destination space, or
  - the active power is allied with the power controlling the destination space.
- Formations may not move into a space containing land units from another power unless the space satisfies one of these conditions:
  - all units in the space are allies of the active power (and this is not a fortified space where one ally has another ally under siege),
  - all units in the space are enemies of the active power (and this is not a fortified space where one enemy has another enemy under siege),
  - this is a space controlled by an enemy power and all units in the space are either from that enemy power or allied to them. When resolving this movement, treat the units already in the space as “enemy units” for all purposes. Adjacent units from a power with units in the space are also considered as enemy units and may intercept into the space if desired.
  - this is a fortified space under siege where either: (a) all units inside the fortification are allied to the active power and all besieging units are enemies of the active power, or (b) all units inside the fortification are enemies of the active power and all besieging units are allied to the active power.

Independent regulars in an independent key ([Section 22.6](22-minor-powers.md#226-independent-keys)) never prevent the entry of a formation, though that formation might have to fight off troops from an enemy power before being able to siege the independent key.

- No army leader or unit may participate in a Move action if it was part of a formation that lost a field battle earlier in the impulse.
- No army leader or unit may participate in a Move action if it occupies an enemy fortified space that their power placed under siege ([Section 15](15-siege.md)) earlier in the impulse.
- One or more army leaders may move without accompanying land units as long as they don’t enter a space controlled by an enemy power or containing enemy units. If an army leader is ever alone in an unfortified space when enemy land units enter due to enemy movement, retreat, or interception, that leader is captured. Place the captured leader on the enemy power card. He may be regained in the Diplomacy Phase of an upcoming turn (see [Section 9](09-diplomacy.md)).

The two Move actions follow the same procedure:

### Land Movement Procedure

1. **Declare Formation:** The active power declares which formation of land units and army leaders will be moved.
2. **Declare Destination Space:** The active power declares the destination space for the move. The destination must be adjacent to the formation’s current space.
3. **Expend CPs:** Two CPs are expended if the move is over a pass; otherwise the cost is just one CP.
4. **Play Response Cards:** Other powers may play the Response cards *Foul Weather* and *Gout* to disrupt this Move action.
5. **Conduct any Interceptions:** Interceptions ([Section 13.2](#132-interception)) may occur if an enemy stack is adjacent to the destination space. Interceptions may add enemy units to the space being entered. Once all interceptions have been resolved, the land units and army leaders being moved are placed in the destination space. If any interceptions succeeded, skip to Step 8 and resolve a field battle.
6. **Conduct Avoid Battle:** If the destination space contains enemy land units, all or some of them may try to avoid battle ([Section 13.3](#133-avoid-battle)).
7. **Withdraw into Fortification:** If after unsuccessful interception and avoid battle attempts (if any) the enemy stack in a fortified destination space has 4 or fewer units present, those enemy units have the option of withdrawing into fortifications ([Section 13.4](#134-withdrawing-into-fortifications)).
8. **Fight Field Battle:** If enemy land units are still present in the space, and those land units are not inside fortifications, then a field battle occurs in this space ([Section 14](14-field-battle.md)).

## 13.2 Interception

An enemy power with land units adjacent to a Move action’s destination space may attempt to intercept the moving formation. If multiple enemy stacks are adjacent to the destination space, each may attempt to intercept. Each such attempt is announced and resolved before announcing and resolving any other attempts. If multiple stacks from different enemy powers all want to intercept, resolve the interception attempts in Impulse Order. Once one power succeeds, no other power may attempt an interception (even if that other power is an ally of the intercepting power). Formations belonging to the successful intercepting power may however continue to attempt to intercept from any number of adjacent spaces.

**Restrictions:**

- Formations moving due to avoid battle, interception, and retreats may not be intercepted.
- Formations may never intercept across a pass.
- Only units of a power that is At War with the active power may intercept.
- Units and army leaders that have already tried to intercept a movement in this same impulse (whether or not they were successful) may not try to intercept again.
- Units and army leaders currently under siege may not try to intercept. If a besieging force moves out of a space under siege, the stack formerly under siege may not intercept the move out of that fortified space.
- All land units and army leaders allocated in Step 1 of the Interception Procedure (see below) must start the Move action in the same space and it must be permissible to move them in a single formation.
- Leaders may not intercept by themselves unless the destination space contains units friendly to that leader.
- Formations moving into a friendly fortified space that is not under siege may not be intercepted.
- Formations moving into a space that already contains land units may only be intercepted if the intercepting units belong to the same power as the units in the destination space, or to a power allied to the units in the destination space. Such an interception is not allowed if there are units under siege (from any power) at the start of the active formation’s move. This rule also prevents intercepts into an empty, fortified space by units that are not either from the power that controls the space or an ally of that controlling power.
- Units may not intercept into a space controlled by another power unless the power controlling the space is either an enemy or an ally of the intercepting units.

### Interception Procedure

1. **Declare Formation:** An intercepting power with land units and/or army leaders in a space adjacent to the movement destination declares which formation will attempt an interception. This formation does not need to include all of the units present.
2. **Roll Dice:** The intercepting power rolls two dice and adds the best single Battle Rating of an army leader (if any) in the intercepting formation to the dice sum. The Ottoman power adds 1 to its result if at least 1 cavalry unit is in the intercepting formation. A non-Ottoman power subtracts 1 from the result if it is trying to intercept a stack containing Ottoman cavalry. If the modified dice roll is 9 or more, the Interception Attempt is successful.
3. **Place in Destination Space:** If successful, the intercepting formation is placed in the destination space. This formation is treated as if it were present in the space before the moving formation arrived. Once one power succeeds, no other power may attempt an intercept (even if that other power is an ally of the intercepting power).
4. **Repeat for other Formations:** Return to Steps 1-3 and resolve interception attempts from any other adjacent space. Additional attempts from a space already chosen in Step 1 are not permitted.
5. **Fight Field Battle:** If any of the interceptions were successful, fight a field battle ([Section 14](14-field-battle.md)) in the destination space. All units from the intercepting power must participate in this battle; they may not avoid battle or withdraw into a fortification.

## 13.3 Avoid Battle

When a power enters a space containing a stack of enemy land units, some or all of those enemy units may try to move to an adjacent space to avoid battle. If the destination space contains land units from more than one major power (who are allies), each major power may, in impulse order, announce and resolve an avoid battle attempt. Each such attempt is announced and resolved before announcing and resolving any other attempts. Minor power allies in that space avoid battle as a single group with units of their affiliated major power. A power is never required to try to avoid battle; it is always optional.

**Restrictions:**

- Units may not avoid battle into an independent space or a space controlled by another power unless that power is an ally of the power avoiding battle.
- Units may not avoid battle into a space in unrest or a space containing enemy units.
- Units may not avoid battle into a sea zone.
- Units may not avoid battle into the space just vacated by the enemy formation the units are trying to avoid.
- Units and army leaders currently under siege may not avoid battle.
- Units of a power may not avoid battle if any units of that power intercepted into the battle space during this Move action.
- A leader alone in a space may not avoid battle. (If the space is unfortified, he is captured ([13.1](#131-land-movement-procedure)); if the space is fortified he must withdraw inside).

### Avoid Battle Procedure

1. **Declare Attempts:** Each major power with land units in the destination space of the Move action declares and resolves (in impulse order) an avoid battle attempt. Follow steps 2-5 for each such power before going on to the next.
2. **Designate Destination Space:** This power designates an adjacent space into which the units avoiding battle will try to move. The space must satisfy the restrictions listed above.
3. **Choose Units:** The power chooses which land units and army leaders will attempt to avoid battle. The total number of units chosen may exceed the number that can be moved as a single formation. Any number of units may be left out of the avoid battle attempt (you can even leave out all land units to have an army leader avoid battle by himself).
4. **Roll Dice:** The power avoiding battle rolls two dice and adds the best single Battle Rating of an army leader (if any) present in the stack of units leaving the space to the dice sum. The Ottoman power adds 1 to its result if at least 1 cavalry unit is in the stack avoiding battle. A non-Ottoman power subtracts 1 from the result if it is trying to avoid a formation containing Ottoman cavalry. If the modified dice roll is 9 or more, the Avoid Battle Attempt is successful. *Exception: If every unit in the formation attempting to Avoid Battle has already lost a field battle during this impulse, it may Avoid Battle automatically—no dice roll is necessary.*
5. **Place in Destination Space:** If successful, the units selected to avoid battle are placed in the chosen adjacent space.
6. **Repeat for other Formations:** Return to Steps 2-5 for each remaining power with units in the destination space of the Move action.

## 13.4 Withdrawing into Fortifications

Enemy units in the destination space may withdraw inside fortifications in Step 7 of the movement procedure if the following conditions are all met:

- the destination space is fortified,
- the enemy power (or an ally of the enemy power) controls the destination space,
- there were 4 or fewer units (plus any number of army leaders) present in the space after interception and avoid battle attempts were resolved.

A power is never required to withdraw into its fortifications; it is always optional. If they do withdraw, all units present must withdraw together. If units from more than one power are defending the space when the active formation enters, the power controlling the space decides whether or not to withdraw into the fortifications. If the units decide to withdraw inside fortifications, a field battle is avoided during this impulse. If the active formation has more units than the number of units inside the fortification, this fortification is now under siege ([Section 15](15-siege.md)). If the active formation does not have more units, it has two choices:

1. If there are CP remaining to be played in this impulse, the active formation may spend 1 CP (or 2 CPs if the move is over a pass) to continue movement into an adjacent space. [However, if they are later forced to retreat from this new space back into the fortified space, they are eliminated.]
2. Otherwise the active formation must retreat back into the space from which it entered the fortified space. This retreat does not cost any CP, but the retreat must abide by all retreat restrictions listed in [Section 14.1](14-field-battle.md#141-retreat).

<!-- nav-footer -->
---

← [12. Control & Unrest](12-control-and-unrest.md) | [Table of Contents](../README.md) | [14. Field Battle](14-field-battle.md) →
