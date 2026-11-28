# Events: organized events, their crew and roles

Experimental, since v0.57.0 (`meydan.events`; extra `access` for the roles). Until v0.56.0 this
name was the domain-event machinery, which is now [`meydan.bus`](bus.md).

An **event** here is something someone organizes for others: a concert, a conference, a race, a
festival. The app keeps its own row for it (its table, its fields); meydan knows it by a
reference `"<type>:<id>"` and gives what every organized event has in common.

```
Kind("app.concert", object_type="concert", roles=(Role("organizer", "Organizer"),
                                                  Role("stage_manager", "Stage manager")))
```

## Crew and roles
The **crew** are the people tied to the event; each acts within their **roles**, as the app's
kind defines them, most senior first. Roles are meydan.access assignments on the event's object
(data first, OpenFGA follows), so the app's access model says what each role may do (an
organizer edits it; a stage manager runs the running order). Someone may hold several.

```python
events = Events(tables, [CONCERT])
events.assign_role(conn, "app.concert", show_id, actor_id, "organizer", by=who)  # False: had it
events.crew(conn, "app.concert", show_id)  # [CrewMember(actor_id, roles), ...] each once
events.events_of(conn, "app.concert", actor_id)  # [(event id, role)]
events.remove_role(conn, "app.concert", show_id, actor_id, "organizer", by=who)
```

Every change is audited (`event:role:assigned:<role>`, by whoever made it) and becomes a domain
event on the bus (`event.role.assigned`, `event.role.removed`), e.g. to tell the person.

**Not booking's staff.** In meydan.booking, staff are the people who give a service, with shifts
(a stylist, a trainer). An event's crew hold roles on one event. A booking can belong to an event
(its program reserves a place: a session takes a hall), but they stay apart.

In the access model, give the event's type the roles and let the platform's admins hold them
too (`define organizer: [actor] or admin from instance`), so the team keeps access to every
event while organizers get only theirs.

## Seams (not built)
- **Participation**: people or parties take part (meydan.party: a party's subject is the event's
  reference), with capacity and an alternates list.
- **Tickets**: meydan.pay dues for taking part.
- **Program**: sub-events in time and place (sessions, sets, rounds), with meydan.booking for the
  places.

What happens inside an event (its own operations: a running order, rounds, results) is the
app's: every kind of event is organized its own way.
