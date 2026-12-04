// Day 30 (the lead: d16_web/d17_web fail outside CI): the page's dates and clock times as CI formats them, on any
// machine. CI's node step pins LC_ALL=en_US.UTF-8 and TZ=UTC (scripts/ci/run.sh); a run without them (this host's
// LANG=en_DK.UTF-8, a TZ west of UTC) read "airs 4 Mar 2099" for "airs Mar 4, 2099" and "22.11" for "03:11": 9 failures
// in the full node run. The page asks with no locale (`toLocaleDateString(undefined, …)`), so the harness's Date answers
// such a call as CI does: en-US, and UTC unless the call names a time zone. Nothing the tests assert changed.
'use strict';

const LOCALE = 'en-US';
const ZONE = 'UTC';
// The local day and hour too (`fmtDay`'s "today" is the viewer's local day): this test process runs in UTC, as CI's.
// Node applies a TZ set at run time; a locale can't be, hence the Date and Intl below.
process.env.TZ = ZONE;
const opts = (o) => ({ timeZone: ZONE, ...(o ?? {}) });

// A Date class (the harness's own fake, or the real one) whose toLocale*String default to en-US and UTC.
function pinnedDate(Base = Date) {
  return class extends Base {
    toLocaleString(locales, o) { return super.toLocaleString(locales ?? LOCALE, opts(o)); }
    toLocaleDateString(locales, o) { return super.toLocaleDateString(locales ?? LOCALE, opts(o)); }
    toLocaleTimeString(locales, o) { return super.toLocaleTimeString(locales ?? LOCALE, opts(o)); }
  };
}

// An Intl whose DateTimeFormat defaults to en-US and UTC the same way (the page's DAY_FORMAT, DATE_FORMAT: `fmtDay`'s
// "Mar 4, 2099"); everything else is the real Intl's.
function pinnedIntl(Base = Intl) {
  function DateTimeFormat(locales, o) { return new Base.DateTimeFormat(locales ?? LOCALE, opts(o)); }
  DateTimeFormat.prototype = Base.DateTimeFormat.prototype;
  DateTimeFormat.supportedLocalesOf = Base.DateTimeFormat.supportedLocalesOf;
  return Object.create(Base, { DateTimeFormat: { value: DateTimeFormat } });
}

module.exports = { pinnedDate, pinnedIntl, LOCALE, ZONE };
