package app.mikey;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * What the phone can do without the computer, read out of the words that were said. As with
 * core/reflex on the computer, a request matches whole or not at all. No Android in here, so
 * that tests/test_android_app.py can run it.
 */
final class Asked {
    /** In place of a time: none was said, and one that is not within the next day. */
    static final int NO_TIME = -1, TOO_FAR = -2;

    final String what, text;
    /** Percent, seconds or minute of the day, whichever it is about. */
    final int n;

    private Asked(String what, String text, int n) {
        this.what = what;
        this.text = text;
        this.n = n;
    }

    private static Pattern p(String s) { return Pattern.compile(s); }

    private static final Pattern LEAD = p("^(?:(?:hey|hi|ok|okay|so|well|and|now|please|just|mikey|mickey"
        + "|can you|could you|would you|will you|i want you to|i need you to)\\b[\\s,.!]*)+");
    private static final Pattern TAIL = p("(?:[\\s,]*\\b(?:please|mikey|sir|for me|thanks|thank you"
        + "|(?:on|in) (?:my|the|this) (?:phone|realme|mobile)))+$");
    private static final String IS = "(?:'?s| is)";

    private static final String[][] FIXED = {
        {"time", "what time is it(?: now)?|what" + IS + " the time(?: now)?|(?:tell me )?the time"},
        {"date", "what" + IS + " (?:the |today'?s )?(?:date|day)(?: today)?|what day is (?:it|today)(?: today)?"},
        {"battery", "(?:(?:how|what)" + IS + " (?:the|my|your) )?battery(?: level| status| percentage)?|how much battery.*"},
        {"torch_on", "(?:turn|switch|put) on (?:the |my )?(?:torch|flash ?light|flash)|(?:turn|switch) (?:the |my )?(?:torch|flash ?light) on"
            + "|(?:torch|flash ?light) on"},
        {"torch_off", "(?:turn|switch|put) off (?:the |my )?(?:torch|flash ?light|flash)|(?:turn|switch) (?:the |my )?(?:torch|flash ?light) off"
            + "|(?:torch|flash ?light) off"},
        {"volume_up", "(?:turn )?(?:the )?volume up|turn up the volume|turn it up|louder|increase (?:the )?volume"},
        {"volume_down", "(?:turn )?(?:the )?volume down|turn down the volume|turn it down|quieter|(?:decrease|lower) (?:the )?volume"},
        {"mute", "mute(?: (?:the )?(?:sound|volume|phone))?"},
        {"unmute", "unmute(?: (?:the )?(?:sound|volume|phone))?"},
        {"play", "(?:play|resume)(?: (?:the |my |some )?(?:music|song|video))?"},
        {"pause", "(?:pause|stop)(?: the)? (?:music|song|video)|pause"},
        {"next", "(?:play |skip to )?(?:the )?next (?:song|track)|skip(?: this)?(?: song| track)?"},
        {"previous", "(?:play |go back to )?(?:the )?(?:previous|last) (?:song|track)"},
    };
    private static final Pattern VOLUME = p("(?:(?:set|turn|put) )?(?:the )?volume (?:(?:up|down) )?(?:to |at )?(\\d{1,3})(?: ?%| percent)?");
    private static final Pattern YOUTUBE = p("(?:play|search(?: for)?|find) (.+) on you ?tube|search you ?tube for (.+)");
    private static final Pattern SEARCH = p("(?:search (?:(?:the )?(?:web|internet)|google|online) for|google|search for) (.+)");
    private static final Pattern WEATHER = p("(?:(?:what|how)" + IS + " |tell me )?(?:the )?(?:weather|temperature|forecast)(?: like)?"
        + "(?: today| right now| now| outside)?(?: (?:tomorrow))?(?: (?:in|for|at) (.+?))?(?: today| right now| now| tomorrow)?"
        + "|(?:will it|is it going to) rain(?: today| tomorrow)?(?: in (.+?))?(?: today| tomorrow)?");
    private static final Pattern OPEN = p("(?:open|launch|start|run|go to)(?: up)?(?: the| my)? (.+?)(?: app| application)?");
    private static final Pattern ABOUT = p("(?:(?:who|what)(?:'?s| is| are| was| were)|tell me about|define)(?: an?| the)? (.+)");
    /** Not for an encyclopedia: about somebody here, which is nobody else's business, or about something just said. */
    private static final Pattern OURS = p("\\b(?:i|me|my|mine|you|your|we|us|our|this|that|it|he|she|him|her|they|them"
        + "|today|tonight|tomorrow|yesterday|now|latest|current(?:ly)?)\\b");

    private static final Pattern TIMER = p("(?:(?:set|start|create|put) .*)?\\btimer\\b.*");
    private static final Pattern ALARM = p("(?:(?:set|create|put) .*)?\\balarm\\b.*|wake me\\b.*");
    private static final Pattern REMIND = p("(?:set (?:a |an )?)?(?:remind me|reminder) (.+)");
    private static final Pattern SPAN = p("\\b(?:(\\d+|an?)( and a half)?|(half an)) (second|minute|hour)s?( and a half)?\\b");
    private static final Pattern CLOCK = p("(?:\\b(?:at|by|for|around) )?\\b(?:(noon|midday|midnight)"
        + "|(half past|quarter past|quarter to) (\\d{1,2})"
        + "|(\\d{1,2})(?:[ :.](\\d{1,2}))? ?([ap])\\.? ?m\\b\\.?"
        + "|(\\d{1,2})[ :.](\\d{2})\\b)(?: o'?clock)?|\\b(?:at|by|for) (\\d{1,2})\\b(?! ?(?:second|minute|hour|day))(?: o'?clock)?|\\b(\\d{1,2}) o'?clock");
    private static final Pattern DAY = p("\\b(?:(?:on|next|this|in the) )?(today|tonight|tomorrow|morning|afternoon|evening|night"
        + "|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\\b");

    /** What `said` asks for, or null if that needs the computer. `now` is the minute of the day. */
    static Asked of(String said, int now) {
        String s = said.toLowerCase(Locale.ROOT).replace('’', '\'').replaceAll("[\\s.!?]+$", "").replaceAll("\\s+", " ").trim();
        s = TAIL.matcher(LEAD.matcher(s).replaceFirst("")).replaceFirst("").trim();
        if (s.isEmpty() || s.matches(".*\\b(?:my|the|this) (?:computer|laptop|pc|desktop)\\b.*")) return null;
        for (String[] one : FIXED) if (s.matches(one[1])) return new Asked(one[0], "", 0);

        String counted = digits(s);
        Matcher m = VOLUME.matcher(counted);
        Asked sum = sum(counted);
        if (sum != null) return sum;
        if (m.matches()) return new Asked("volume", "", Math.min(100, Integer.parseInt(m.group(1))));
        if ((m = REMIND.matcher(counted)).matches()) return timed(m.group(1), now, false);
        if (TIMER.matcher(counted).matches()) {
            Asked t = timed(counted, now, false);
            return t.what.equals("timer") ? t : new Asked("timer", "", NO_TIME);
        }
        if (ALARM.matcher(counted).matches()) return timed(counted, now, counted.startsWith("wake"));

        if ((m = YOUTUBE.matcher(s)).matches()) return new Asked("youtube", first(m), 0);
        if ((m = WEATHER.matcher(s)).matches()) return new Asked("weather", first(m), s.contains("tomorrow") ? 1 : 0);
        if ((m = SEARCH.matcher(s)).matches()) return new Asked("search", first(m), 0);
        if ((m = OPEN.matcher(s)).matches()) return new Asked("open", first(m), 0);
        if ((m = ABOUT.matcher(s)).matches() && !OURS.matcher(m.group(1)).find()) return new Asked("about", first(m), 0);
        return null;
    }

    private static final String N = "(\\d+(?:\\.\\d+)?)";
    private static final Pattern SUM = p("(?:(?:what|how much)" + IS + " |calculate )?" + N
        + " ?(plus|\\+|minus|-|times|x|\\*|into|multiplied by|divided by|over|/|percent of|% of) ?" + N);

    /** Worked out here: a small model gets sums wrong and sounds sure. NO_TIME: a sum, but not one of these. */
    private static Asked sum(String s) {
        s = s.replaceAll("\\b(\\d)00(?: and)? (\\d{2})\\b", "$1$2").replaceAll("\\b(\\d)00(?: and)? (\\d)\\b", "$10$2").replace(" point ", ".");
        Matcher m = SUM.matcher(s);
        if (!m.matches()) return s.matches(".*\\d.* (?:plus|minus|times|multiplied by|divided by|percent of|% of|square root|squared)\\b.*|.*square root.*")
            ? new Asked("sum", "", NO_TIME) : null;
        BigDecimal a = new BigDecimal(m.group(1)), b = new BigDecimal(m.group(3)), is;
        String how = m.group(2);
        if (how.matches("plus|\\+")) is = a.add(b);
        else if (how.matches("minus|-")) is = a.subtract(b);
        else if (how.matches("divided by|over|/")) {
            if (b.signum() == 0) return new Asked("sum", "", NO_TIME);
            is = a.divide(b, 4, RoundingMode.HALF_UP);
        } else if (how.endsWith("of")) is = a.multiply(b).divide(new BigDecimal(100));
        else is = a.multiply(b);
        return new Asked("sum", is.signum() == 0 ? "0" : is.stripTrailingZeros().toPlainString(), 0);
    }

    /** Whether a small model that can only talk is the one to ask. Not for what has to be done, what is
     *  personal or new, and who somebody is: it makes people up. */
    static boolean forTalk(String said) {
        String s = said.toLowerCase(Locale.ROOT).replace('\u2019', '\'');
        return !OTHERS.matcher(s).find();
    }

    private static final Pattern OTHERS = p("\\bwho(?:'?s| is| are| was| were)\\b(?! the first\\b)"
        + "|\\b(?:e-?mails?|whats ?app|messages?|calendar|schedule|meetings?|news|headlines|scores?|stock|prices?|latest)\\b"
        + "|\\b(?:send|text|call|remind|book|order|buy|pay|delete|remember)\\b"
        + "|\\b(?:my|the|this|your|for) screen\\b|\\bplay (?:the|a|an|my|this|some)\\b|^(?:open|play|tap|press|type|scroll|swipe|read)\\b"
        + "|\\b(?:my|the|this) (?:computer|laptop|pc|desktop|files?|folders?|notes|photos|documents?)\\b");

    private static String first(Matcher m) {
        for (int i = 1; i <= m.groupCount(); i++) if (m.group(i) != null) return m.group(i).trim();
        return "";
    }

    /** A timer for "in ten minutes", an alarm for "at seven", and what either is for. */
    private static Asked timed(String s, int now, boolean waking) {
        boolean plain = TIMER.matcher(s).matches() || ALARM.matcher(s).matches(); // no "in" needed
        Matcher m = SPAN.matcher(s);
        double seconds = 0;
        String rest = s;
        while (m.find()) {
            boolean in = s.substring(0, m.start()).matches(".*\\bin(?: about)? ?$") || s.startsWith(" from now", m.end());
            if (!plain && !in && seconds == 0) continue; // "exercise for 5 minutes" is what to do, not when
            double size = m.group(3) != null ? 0.5 : m.group(1).startsWith("a") ? 1 : Double.parseDouble(m.group(1));
            if (m.group(2) != null || m.group(5) != null) size += 0.5;
            seconds += size * (m.group(4).equals("hour") ? 3600 : m.group(4).equals("minute") ? 60 : 1);
            rest = rest.replace(m.group(), " ");
        }
        if (seconds > 86_400) return new Asked("timer", "", TOO_FAR);
        if (seconds > 0) return new Asked("timer", label(rest), (int) seconds);

        Matcher c = CLOCK.matcher(s);
        if (!c.find()) return new Asked("alarm", "", NO_TIME);
        int hour, minute = 0;
        String half = c.group(6);
        if (c.group(1) != null) {
            hour = c.group(1).equals("midnight") ? 0 : 12;
            half = hour == 0 ? "a" : "p";
        } else if (c.group(2) != null) {
            hour = Integer.parseInt(c.group(3));
            minute = c.group(2).startsWith("half") ? 30 : 15;
            if (c.group(2).endsWith("to")) {
                hour = hour == 1 ? 12 : hour - 1;
                minute = 45;
            }
        } else {
            hour = Integer.parseInt(c.group(4) != null ? c.group(4) : c.group(7) != null ? c.group(7)
                : c.group(9) != null ? c.group(9) : c.group(10));
            String min = c.group(4) != null ? c.group(5) : c.group(8);
            if (min != null) minute = Integer.parseInt(min);
        }
        if (hour > 23 || minute > 59) return new Asked("alarm", "", NO_TIME);

        String without = s.substring(0, c.start()) + " " + s.substring(c.end()), day = "";
        Matcher d = DAY.matcher(without);
        while (d.find()) {
            String it = d.group(1);
            if (it.endsWith("day") && !it.equals("today")) return new Asked("alarm", "", TOO_FAR);
            if (it.equals("today") || it.equals("tonight") || it.equals("tomorrow")) day = it;
            if (half == null && it.equals("morning")) half = "a";
            else if (half == null && it.matches("tonight|afternoon|evening|night")) half = "p";
        }
        if (half == null && waking) half = "a";
        List<Integer> could = new ArrayList<>();
        if (hour > 12) could.add(hour * 60 + minute);
        else {
            if (!"p".equals(half)) could.add(hour % 12 * 60 + minute);
            if (!"a".equals(half) && hour > 0) could.add((hour % 12 + 12) * 60 + minute);
        }
        String on = day;
        if (!on.equals("tomorrow")) could.sort((a, b) -> Math.floorMod(a - now - 1, 1440) - Math.floorMod(b - now - 1, 1440));
        if (on.equals("today") || on.equals("tonight")) could.removeIf(t -> t <= now);
        if (could.isEmpty()) return new Asked("alarm", "", TOO_FAR);
        int at = could.get(0);
        // "At 5" is five in the afternoon, unless that would be the odd reading.
        for (int t : could) if (t >= 7 * 60 && t < 23 * 60) { at = t; break; }
        // The phone's clock rings at the next such time, and that would be today.
        if (on.equals("tomorrow") && at > now) return new Asked("alarm", "", TOO_FAR);
        return new Asked("alarm", waking ? "time to wake up" : label(DAY.matcher(without).replaceAll(" ")), at);
    }

    /** What is left once the time is out of it: "call mum". */
    private static String label(String s) {
        return s.replaceAll("\\b(?:set|start|create|put|timer|alarm|from now)\\b", " ").replaceAll("\\s+", " ").trim()
            .replaceAll("^(?:(?:an?|the|for|to|about|that|on|in|and|called|at)\\b ?)+", "")
            .replaceAll("(?:^| )(?:(?:an?|for|in|on|at|and|to)(?: |$))+$", "").trim();
    }

    private static final List<String> ONES = List.of("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
        "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen");
    private static final List<String> TENS = List.of("ten", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety");

    /** "Seven twenty five" is "7 25": the phone's own hearing writes numbers as words. */
    static String digits(String s) {
        StringBuilder out = new StringBuilder();
        String[] words = s.replace('-', ' ').split(" ");
        for (int i = 0; i < words.length; i++) {
            int one = ONES.indexOf(words[i]), ten = words[i].isEmpty() ? -1 : TENS.indexOf(words[i]);
            if (one >= 0 && i + 1 < words.length && words[i + 1].equals("hundred")) {
                out.append(one).append("00 ");
                i++;
            } else if (one >= 0) {
                out.append(one).append(' ');
            } else if (ten > 0) {
                int and = i + 1 < words.length ? ONES.indexOf(words[i + 1]) : -1;
                boolean both = and > 0 && and < 10;
                out.append(ten * 10 + (both ? and : 0)).append(' ');
                if (both) i++;
            } else {
                out.append(words[i]).append(' ');
            }
        }
        return out.toString().trim();
    }
}
