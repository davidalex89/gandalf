## Personal data (this plan has the privacy review on)

The output format above gains one more list. A separate privacy reviewer works from it.

- **personal_data** (`PD-n`, never reused): each kind of personal data the feature
  collects, keeps, shows or sends on. Personal data is anything that identifies a person or
  could be traced back to one. For each, give a plain `name`, its `category` (a name from
  the list of data categories below, copied exactly, or `other` when none fits), `whose` it
  is, `why` the feature needs it, `kept_where` (the table, file, log or service that holds
  it), `kept_for` (how long, or "until the account is deleted" if that is the truth) and
  `readable_by` (everyone who can read it back, as a list). Include data the feature only
  passes through, and data that is stored today and that the feature starts to show or
  combine. If the feature handles none, send an empty list: `"personal_data": []`.
- Describe each kind of data **in general terms**. Never copy actual values (names, email
  addresses, ids, phone numbers) from the repo, its fixtures or the intent brief into the
  design.
- A decision may have `source` kind `privacy`, with the privacy finding's id (`P-n`) as
  `ref`, for a change a privacy finding asked for.
- On a re-run, `personal_data` goes in the patch as entries added or changed, matched by
  `id`; the ids in `remove` may name personal data entries too.

  ```json
  {"id": "PD-1", "name": "The list of projects a member has favourited", "category": "a name from the list below",
   "whose": "Members", "why": "To show each member their own favourites", "kept_where": "The favorites table",
   "kept_for": "Until the member removes the favourite or loses access to the project",
   "readable_by": ["the member", "support staff"]}
  ```
