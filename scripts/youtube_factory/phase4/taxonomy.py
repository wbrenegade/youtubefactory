"""Problem taxonomy used to cluster YouTube video titles into topic opportunities.

This is a classification vocabulary, not a topic list: a concept only becomes a candidate when
real search results contain videos whose titles match it. Seeds (data/discovery_seeds.json)
decide what is searched; this file decides which titles describe the *same* problem.

Rules that keep clusters honest:
- Each title is assigned to exactly one concept: the most specific match (specificity 4 > 1),
  ties broken by the earliest match in the title. "Car clicks but won't start" is a click/no-crank
  problem, never the generic "won't start" bucket.
- Technically different problems get different concepts (cranks-no-start vs no-crank vs
  starts-then-dies; white vs blue vs black smoke; each OBD2 code on its own except P0301-P0312,
  which share one single-cylinder-misfire procedure).
- Specificity-1 concepts are broad buckets ("transmission problems"). They are reported but are
  not eligible for automatic next-topic selection because they are too broad for one video.
- `evergreen` and `channel_fit` are editorial 0-1 judgements, stored with every score so they
  can be audited; they never stand in for measured demand.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

NEG = r"(?:won't|will not|doesn't|does not|didn't|did not|isn't|is not|not|no|can't|cannot|wouldn't|would not)"
START = r"(?:start|starting|start up|fire|fire up|run)"


@dataclass(frozen=True)
class Concept:
    id: str
    label: str
    kind: str  # symptom | component | code | general
    category: str
    specificity: int  # 1 broad bucket, 2 symptom family, 3 specific symptom/component, 4 code / explicit comparison
    evergreen: float
    channel_fit: float
    patterns: tuple[str, ...]
    question: str
    related: tuple[str, ...] = ()
    title: str = ""
    compiled: tuple[re.Pattern, ...] = field(default=(), compare=False, repr=False)

    @property
    def working_title(self) -> str:
        if self.title:
            return self.title
        if self.kind == "component":
            return f"{self.label}? How to Test Before You Replace It"
        if self.kind == "general":
            return f"{self.label}: Where to Start Before You Replace Anything"
        return f"{self.label}? What to Check Before You Replace Parts"


def _c(id, label, kind, category, spec, evergreen, fit, patterns, question, related=(), title=""):  # noqa: A002
    return Concept(id, label, kind, category, spec, evergreen, fit, tuple(patterns), question, tuple(related), title,
                   tuple(re.compile(p) for p in patterns))


CONCEPTS: tuple[Concept, ...] = (
    # ---------------------------------------------------------------- starting
    _c("cranks_no_start", "Engine Cranks But Won't Start", "symptom", "starting", 3, 1.0, 1.0, [
        rf"\bcrank(?:s|ing)?\b,? ?(?:but|and|,)? ?(?:it )?{NEG} {START}\b",
        rf"\bturns? over\b,? ?(?:but|and)? ?(?:it )?{NEG} {START}\b",
        rf"\bcrank(?:s|ing)? (?:fine|good|normally|ok|okay|strong)\b,? ?(?:but|and)? ?(?:it )?{NEG} {START}\b",
        r"\bno[- ]start\b,? ?(?:but |with |and )?(?:it |engine )?cranks\b",
        r"\bcrank,? no start\b",
    ], "Why does an engine crank but not start, and what should be checked first?", ("no_crank", "starts_then_dies", "fuel_pump", "crank_sensor")),
    _c("clicks_no_start", "Car Clicks But Won't Start", "symptom", "starting", 3, 1.0, 1.0, [
        rf"(?<!no )(?<!without )\bclick(?:s|ing)?\b.{{0,30}}\b{NEG} (?:start|crank|turn over)",
        rf"\b{NEG} (?:start|crank)\b.{{0,25}}(?<!no )(?<!without )\bclick",
        r"\b(?:single|one|rapid|fast|repeated) click",
        r"\bclicking (?:noise|sound) when (?:trying to )?start",
    ], "Why does a car click but not start?", ("battery_drain", "no_crank", "starter", "battery_failing")),
    _c("no_crank", "Car Won't Crank or Turn Over", "symptom", "starting", 3, 1.0, 1.0, [
        r"\b(?:won't|will not|doesn't|does not|no) crank\b",
        r"\b(?:won't|will not|doesn't|does not) turn over\b",
        r"\bnothing happens when (?:i |you )?turn the key",
    ], "Why won't a car crank or turn over when the key is turned?", ("clicks_no_start", "starter", "cranks_no_start")),
    _c("starts_then_dies", "Car Starts Then Dies", "symptom", "starting", 3, 1.0, 1.0, [
        r"\bstarts?\b.{0,20}\b(?:then|and then|but then|but|and) (?:dies|stalls|shuts off|cuts off|dies out)\b",
        r"\bstart(?:s)? and die",
    ], "Why does a car start and then immediately die?", ("cranks_no_start", "stalling")),
    _c("hard_start", "Car Is Hard to Start", "symptom", "starting", 3, 1.0, 1.0, [
        r"\bhard (?:to )?start", r"\blong crank", r"\bcranks? (?:too |a )?long", r"\bstarts? (?:hard|rough)\b",
        r"\btakes? (?:long|forever|a while|a long time|several tries|multiple tries) to start",
    ], "Why is a car hard to start, and what should be checked before replacing parts?", ("cranks_no_start",)),
    _c("immobilizer", "Security Light On and Car Won't Start", "symptom", "starting", 3, 0.8, 0.8, [
        r"\bimmobili[sz]er", r"\bsecurity light", r"\bkey not detected", r"\banti[- ]?theft (?:light|system)",
    ], "Why does a security or immobilizer light stop a car from starting?"),
    _c("car_wont_start", "Car Won't Start", "general", "starting", 1, 1.0, 0.9, [
        rf"\b{NEG} start\b", r"\bno[- ]start\b", r"\bwon't start\b",
    ], "What are the main reasons a car won't start?"),

    # ---------------------------------------------------------------- battery / charging
    _c("battery_drain", "Car Battery Keeps Dying", "symptom", "battery", 3, 1.0, 1.0, [
        r"\bbattery\b.{0,20}?\b(?:dying|dies|die|draining|drains|drain|drained|going dead|goes dead|keeps going dead)\b",
        r"\bparasitic (?:draw|drain|battery drain)", r"\bkey[- ]off (?:draw|drain)",
        r"\bwhat'?s draining (?:my|your|the|a) (?:car )?battery",
    ], "Why does a car battery keep dying?", ("battery_failing", "battery_test", "alternator", "not_charging", "battery_vs_alternator", "clicks_no_start", "battery_light")),
    _c("battery_failing", "Signs of a Bad Car Battery", "symptom", "battery", 3, 1.0, 1.0, [
        r"\bsigns?\b.{0,20}\bbattery\b.{0,12}\b(?:dying|bad|weak|failing|going bad|is going|about to die|needs? (?:to be )?replac\w*)",
        r"\b(?:won't|not|doesn't|does not|isn't|can't) hold(?:ing)? (?:a )?charge",
        r"\b(?:signs?|symptoms?) (?:of )?(?:a |your )?(?:bad|dying|weak|failing) (?:car )?battery",
        r"\b(?:bad|weak|failing) (?:car )?battery\b", r"\bbattery (?:is )?(?:bad|weak|failing)\b",
    ], "How can you tell whether a car battery is failing?", ("battery_drain", "battery_test", "battery_vs_alternator")),
    _c("battery_test", "How to Test a Car Battery", "component", "battery", 3, 1.0, 1.0, [
        r"\b(?:test|testing|check|checking|load test|load testing)\b.{0,15}\b(?:car )?battery",
        r"\bbattery (?:test|testing|load test|voltage)",
    ], "How do you properly test a car battery?", ("battery_drain", "battery_failing", "battery_vs_alternator"), title="How to Test a Car Battery Before You Replace It"),
    _c("battery_vs_alternator", "Bad Battery or Bad Alternator", "symptom", "charging", 4, 1.0, 1.0, [
        r"\bbattery or (?:the |a |bad |your )?alternator", r"\balternator or (?:the |a |bad |your )?battery",
        r"\bbattery vs\.? alternator", r"\balternator vs\.? battery",
    ], "How do you tell a bad battery from a bad alternator?", ("battery_drain", "alternator", "battery_test", "battery_failing")),
    _c("battery_light", "Battery Light On While Driving", "symptom", "charging", 3, 1.0, 1.0, [
        r"\bbattery (?:warning )?light\b", r"\bcharging (?:system )?(?:warning )?light", r"\bbattery (?:symbol|indicator)",
    ], "What does a battery warning light mean while driving?", ("alternator", "not_charging", "battery_drain")),
    _c("alternator", "Bad Alternator", "component", "charging", 3, 1.0, 1.0, [
        r"\balternators?\b",
    ], "How do you tell if an alternator is failing, and how do you test it?", ("battery_drain", "not_charging", "battery_vs_alternator", "battery_light")),
    _c("not_charging", "Battery Not Charging While Driving", "symptom", "charging", 3, 1.0, 1.0, [
        r"\b(?:not|isn't|won't|doesn't|no) charg(?:e|ing)\b", r"\bcharging system\b", r"\bundercharg", r"\bovercharg",
    ], "Why isn't the battery charging while the car runs?", ("alternator", "battery_light", "battery_drain")),
    _c("battery_corrosion", "Battery Terminal Corrosion", "symptom", "battery", 3, 1.0, 0.7, [
        r"\bcorro(?:sion|ded)\b",
    ], "What causes battery terminal corrosion and does it matter?", ("battery_drain",)),
    _c("starter", "Bad Starter", "component", "starting", 3, 1.0, 1.0, [
        r"\bstarter\b(?! (?:car|kit|guide|pack))", r"\bstarter (?:motor|solenoid|relay)",
    ], "How do you tell if a starter is failing before replacing it?", ("no_crank", "clicks_no_start")),

    # ---------------------------------------------------------------- engine running
    _c("rough_idle", "Rough Idle", "symptom", "engine", 3, 1.0, 1.0, [
        r"\brough(?:ly)? idl", r"\bidl(?:e|es|ing) rough", r"\b(?:shak|vibrat)\w* (?:at|while|when) (?:idl|stopped|parked)",
        r"\bidle (?:problem|issue)s?", r"\brough running", r"\bruns? rough",
    ], "What causes a rough idle, and how do you narrow it down?", ("misfire", "idle_surge", "vacuum_leak", "obd_p0300")),
    _c("idle_surge", "Idle Surging or RPM Going Up and Down", "symptom", "engine", 3, 1.0, 1.0, [
        r"\b(?:idle|rpms?) (?:surg|fluctuat|hunt|goes up and down|going up and down|bounc|jump|keeps changing)",
        r"\bsurging idle", r"\bhigh idle\b", r"\bidl(?:e|es|ing) high\b",
    ], "Why does engine idle surge or go up and down?", ("rough_idle", "vacuum_leak", "throttle_body")),
    _c("misfire", "Engine Misfire", "symptom", "engine", 2, 1.0, 1.0, [
        r"\bmisfir",
    ], "What causes an engine misfire, and how do you find which part is responsible?", ("rough_idle", "obd_p0300", "obd_p030x", "spark_plugs", "ignition_coil", "cel_flashing")),
    _c("stalling", "Car Stalls While Driving or Stopping", "symptom", "engine", 3, 1.0, 1.0, [
        r"\bstall(?:s|ing|ed)?\b", r"\bdies (?:while|when) (?:driving|stopped|idling|stopping|braking)",
        r"\bshuts? off (?:while|when) (?:driving|stopped|idling)",
    ], "Why does a car stall while driving or when coming to a stop?", ("starts_then_dies", "rough_idle")),
    _c("cel_flashing", "Flashing Check Engine Light", "symptom", "engine", 3, 1.0, 1.0, [
        r"\b(?:flashing|blinking) check engine", r"\bcheck engine light (?:is )?(?:flashing|blinking)",
        r"\b(?:flashing|blinking) (?:engine|cel) light",
    ], "What does a flashing check engine light mean and what should you do?", ("misfire", "obd_p0300", "check_engine_light")),
    _c("read_codes", "How to Read Check Engine Codes", "general", "engine", 2, 1.0, 0.8, [
        r"\bobd[- ]?(?:ii|2)? (?:scanner|reader|scan tool)",
        r"\b(?:read|reading|scan|scanning|pull|pulling|check|checking)\b (?:engine |trouble |obd2? |obd ii |the |your |car |diagnostic )*codes?\b",
    ], "How do you read check engine codes and use them without guessing at parts?", ("check_engine_light", "obd_codes"), title="How to Read Check Engine Codes Before You Replace Parts"),
    _c("check_engine_light", "Check Engine Light On", "general", "engine", 1, 1.0, 0.9, [
        r"\bcheck engine light\b", r"\bcheck engine\b", r"\bengine light\b", r"\bcel\b",
    ], "What should you do when the check engine light comes on?", ("read_codes", "cel_flashing")),
    _c("obd_codes", "OBD2 Trouble Codes", "general", "engine", 1, 1.0, 0.8, [
        r"\b(?:trouble|obd2?|obd ii|diagnostic|engine|fault) codes?\b",
    ], "How do OBD2 trouble codes work?", ("read_codes",)),
    _c("loss_of_power", "Car Losing Power When Accelerating", "symptom", "engine", 3, 1.0, 1.0, [
        r"\b(?:loss|lack|losing|lost|loses|no) (?:of )?power\b", r"\b(?:poor|slow|sluggish|weak|bad) acceleration",
        r"\b(?:won't|will not|doesn't|does not) accelerate", r"\bsluggish\b", r"\bnot accelerating",
        r"\bstruggl\w* to accelerate", r"\bno pickup\b",
    ], "Why does a car lose power or accelerate poorly?", ("hesitation", "limp_mode", "catalytic", "fuel_pump")),
    _c("hesitation", "Engine Hesitates When Accelerating", "symptom", "engine", 3, 1.0, 1.0, [
        r"\bhesitat", r"\bstumbl", r"\bbog(?:s|ging)? down",
    ], "Why does an engine hesitate or stumble on acceleration?", ("loss_of_power", "misfire")),
    _c("limp_mode", "Car Stuck in Limp Mode", "symptom", "engine", 3, 1.0, 0.9, [
        r"\blimp (?:home )?mode",
    ], "What puts a car into limp mode and how do you find the cause?", ("loss_of_power",)),
    _c("fuel_economy_drop", "Bad Gas Mileage All of a Sudden", "symptom", "fuel", 3, 1.0, 1.0, [
        r"\b(?:bad|poor|low|terrible|horrible|worse|lower|decreased|reduced) (?:gas|fuel) (?:mileage|economy)",
        r"\b(?:gas|fuel) mileage (?:drop|dropped|decrease|went down|is bad|getting worse)",
        r"\bburning (?:through )?(?:too much |more )?gas", r"\busing (?:too much|more|a lot of) (?:gas|fuel)",
        r"\b(?:mpg|mileage) (?:dropped|drop|went down)",
    ], "Why does fuel economy suddenly get worse?", ("o2_sensor", "maf", "fuel_injector")),
    _c("fuel_economy_tips", "How to Improve Gas Mileage", "general", "fuel", 2, 0.8, 0.3, [
        r"\b(?:improve|increase|better|save|saving|boost) (?:your )?(?:gas|fuel) (?:mileage|economy)", r"\bsave (?:gas|fuel)\b",
    ], "How can a driver improve fuel economy?", ("fuel_economy_drop",)),

    # ---------------------------------------------------------------- noises
    _c("engine_knock", "Engine Knocking Noise", "symptom", "noise", 3, 1.0, 1.0, [
        r"\b(?:engine|rod|motor|spark) knock", r"\bknocking (?:noise|sound)", r"\bknock(?:s|ing)? (?:when|while|on|at) (?:accelerat|idle|start)",
    ], "What causes engine knocking and how serious is it?", ("engine_tick",)),
    _c("engine_tick", "Engine Ticking Noise", "symptom", "noise", 3, 1.0, 1.0, [
        r"\btick(?:ing)? (?:noise|sound)", r"\b(?:engine|lifter|motor) tick", r"\blifter", r"\bticking\b",
    ], "What causes an engine ticking noise?", ("engine_knock", "exhaust_leak")),
    _c("belt_squeal", "Squealing Belt Noise", "symptom", "noise", 3, 1.0, 1.0, [
        r"\bbelt (?:squeal|squeak|noise|chirp)", r"\bsqueal(?:s|ing)? (?:when|on|at) (?:start|cold start|accelerat|turning)",
        r"\bserpentine belt", r"\b(?:belt )?tensioner",
    ], "What causes a squealing belt noise from the engine?", ("alternator", "power_steering")),
    _c("transmission_whine", "Transmission Whining Noise", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\btransmission whin", r"\bwhin\w* (?:from|in) (?:the )?transmission",
    ], "What causes a whining noise from the transmission?", ("whining_noise",)),
    _c("whining_noise", "Whining Noise While Driving", "symptom", "noise", 2, 1.0, 0.9, [
        r"\bwhin(?:e|es|ing|y)\b",
    ], "What causes a whining noise while driving?", ("transmission_whine", "power_steering", "wheel_bearing")),
    _c("suspension_clunk", "Clunk Over Bumps", "symptom", "suspension", 3, 1.0, 1.0, [
        r"\bclunk\w*\b.{0,25}\b(?:bumps?|turns?|turning|suspension|front end|potholes?)",
        r"\b(?:knock|rattl|clunk)\w* (?:over|on|when going over|when hitting) (?:bumps|potholes)",
        r"\bfront end (?:noise|clunk|knock)", r"\bsuspension (?:noise|clunk|knock)",
    ], "What causes a clunk over bumps?", ("clunk_noise", "rattle")),
    _c("clunk_noise", "Clunking Noise", "symptom", "noise", 2, 1.0, 0.9, [r"\bclunk"], "What causes a clunking noise?", ("suspension_clunk",)),
    _c("wheel_bearing", "Bad Wheel Bearing Noise", "component", "noise", 3, 1.0, 1.0, [
        r"\bwheel bearings?", r"\b(?:humming|roaring|growling|droning) (?:noise|sound)",
    ], "How do you tell if a wheel bearing is bad?", ("whining_noise",)),
    _c("rattle", "Rattling Noise", "symptom", "noise", 2, 1.0, 0.8, [r"\brattl"], "What causes a rattling noise from a car?", ("suspension_clunk", "exhaust_leak")),
    _c("grinding_noise", "Grinding Noise", "symptom", "noise", 2, 1.0, 0.8, [r"\bgrind(?:ing)? (?:noise|sound)"], "What causes a grinding noise?", ("brake_grind",)),
    _c("strange_noise", "Strange Car Noises", "general", "noise", 1, 1.0, 0.7, [
        r"\b(?:strange|weird|funny|odd|unusual|scary|loud) (?:noise|noises|sound|sounds)\b", r"\bnoises?\b (?:when|while|from|in)\b",
    ], "How do you identify where a strange car noise is coming from?"),
    _c("exhaust_leak", "Exhaust Leak", "symptom", "noise", 3, 1.0, 0.8, [r"\bexhaust leak", r"\bexhaust manifold"], "How do you find an exhaust leak?", ("engine_tick",)),

    # ---------------------------------------------------------------- cooling / HVAC
    _c("overheating_idle", "Overheating at Idle but Fine While Driving", "symptom", "cooling", 3, 1.0, 1.0, [
        r"\boverheat\w* (?:at|when|while) (?:idl|stopped|sitting|in traffic|parked)",
        r"\b(?:idl\w*|traffic|stopped|sitting)\b.{0,20}\boverheat",
    ], "Why does a car overheat at idle but cool down while driving?", ("overheating", "radiator_fan")),
    _c("overheating", "Engine Overheating", "symptom", "cooling", 2, 1.0, 1.0, [
        r"\boverheat", r"\brunning hot\b", r"\btemp(?:erature)? gauge (?:high|rising|goes up|going up|climbing|in the red)",
        r"\bengine (?:getting|gets|running) hot",
    ], "What causes an engine to overheat and what should be checked first?", ("overheating_idle", "coolant_loss", "thermostat", "water_pump", "radiator_fan", "head_gasket")),
    _c("coolant_loss", "Losing Coolant With No Visible Leak", "symptom", "cooling", 3, 1.0, 1.0, [
        r"\b(?:losing|loosing|lose|loses|lost|disappearing|missing) (?:coolant|antifreeze)",
        r"\bcoolant (?:leak|loss|disappearing|keeps going down|going down|keeps dropping)",
        r"\bantifreeze leak",
    ], "Where does coolant go when the level keeps dropping?", ("overheating", "head_gasket", "white_smoke")),
    _c("head_gasket", "Blown Head Gasket Symptoms", "component", "cooling", 3, 1.0, 0.9, [r"\bhead gaskets?"], "How do you test for a blown head gasket before condemning the engine?", ("coolant_loss", "white_smoke", "overheating")),
    _c("thermostat", "Bad Thermostat", "component", "cooling", 3, 1.0, 1.0, [r"\bthermostats?\b"], "How do you tell if a thermostat is bad?", ("overheating", "no_heat")),
    _c("water_pump", "Bad Water Pump", "component", "cooling", 3, 1.0, 1.0, [r"\bwater pumps?\b"], "How do you tell if a water pump is failing?", ("overheating", "coolant_loss")),
    _c("radiator_fan", "Radiator Fan Not Working", "component", "cooling", 3, 1.0, 1.0, [r"\b(?:radiator|cooling|engine) fans?\b"], "Why isn't the radiator fan turning on?", ("overheating_idle", "overheating")),
    _c("no_heat", "Heater Blowing Cold Air", "symptom", "hvac", 3, 0.9, 0.9, [
        r"\bno heat\b", r"\bheater (?:not|isn't|won't|doesn't|blowing cold|blows cold|stopped)", r"\bheat(?:er)? (?:not working|blowing cold)",
        r"\bheater core",
    ], "Why is the heater blowing cold air?", ("thermostat", "coolant_loss")),
    _c("ac_warm", "AC Blowing Warm Air", "symptom", "hvac", 3, 0.9, 0.9, [
        r"\b(?:ac|air conditioning|air conditioner)\b.{0,20}\b(?:warm|hot|not cold|not cooling|not working|stopped working|blowing warm|blowing hot)",
        r"\bac (?:compressor|clutch)",
    ], "Why is the car AC blowing warm air?"),

    # ---------------------------------------------------------------- transmission
    _c("hard_shifting", "Transmission Shifting Hard", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\b(?:hard|harsh|rough|jerky|erratic) shift", r"\bshift(?:s|ing)? (?:hard|harsh|rough|late|erratic|jerky)",
        r"\b(?:slams?|slamming|clunks?|jerks?|jerking|bangs?) (?:into|in) (?:gear|drive|reverse|2nd|second|3rd|third)",
        r"\bjerk(?:s|ing|y)? when (?:shifting|changing gears)",
    ], "Why does an automatic transmission shift hard?", ("trans_slipping", "delayed_engagement", "transmission_fluid")),
    _c("trans_slipping", "Transmission Slipping", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\bslip(?:s|ping|page)?\b.{0,20}\b(?:transmission|gears?|out of gear)", r"\btransmission (?:is )?slip",
        r"\brpms? (?:go|goes|going) up but (?:car|it|vehicle) (?:doesn't|does not|won't) (?:go|move|accelerate)",
    ], "What does transmission slipping feel like, and what causes it?", ("hard_shifting", "transmission_fluid")),
    _c("delayed_engagement", "Delayed Engagement Into Drive or Reverse", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\bdelay(?:ed)? (?:engagement|shift|into gear|going into|in (?:drive|reverse))",
        r"\btakes? (?:a while|long|time|forever) to (?:go into|engage|shift into|go in) (?:gear|drive|reverse)",
    ], "Why does a transmission take a long time to engage drive or reverse?", ("hard_shifting", "no_move")),
    _c("no_move", "Car Won't Move in Drive or Reverse", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\b(?:won't|will not|doesn't|does not) (?:move|go)\b.{0,15}\b(?:in )?(?:drive|reverse|gear)", r"\bno (?:reverse|drive)\b",
    ], "Why won't a car move in drive or reverse?", ("delayed_engagement", "trans_slipping")),
    _c("torque_converter", "Torque Converter Shudder", "symptom", "transmission", 3, 1.0, 1.0, [
        r"\btorque converter", r"\btransmission shudder", r"\bshudder\w* (?:at|between|around) \d+",
    ], "What does torque converter shudder feel like and what causes it?", ("hard_shifting", "vibration_accel")),
    _c("transmission_fluid", "Transmission Fluid Check and Problems", "component", "transmission", 3, 1.0, 0.6, [r"\btransmission fluid", r"\batf\b"], "What can transmission fluid condition tell you?", ("hard_shifting", "trans_slipping")),
    _c("cvt", "CVT Transmission Problems", "symptom", "transmission", 2, 0.9, 0.8, [r"\bcvt\b"], "What are the warning signs of CVT problems?", ("trans_slipping",)),
    _c("transmission_general", "Transmission Problems", "general", "transmission", 1, 1.0, 0.8, [
        r"\btransmission (?:problem|issue|symptom|failure|trouble|going out|going bad|failing)s?", r"\b(?:bad|failing) transmission",
        r"\btransmission\b", r"\bgearbox\b",
    ], "What are the warning signs of transmission problems?"),

    # ---------------------------------------------------------------- brakes
    _c("brake_squeal", "Brakes Squealing When Stopping", "symptom", "brakes", 3, 1.0, 1.0, [
        r"\bbrakes? (?:squeal|squeak|screech)", r"\b(?:squeal|squeak|screech)\w* (?:when|while) (?:braking|stopping|you brake|i brake|applying)",
        r"\b(?:squeaky|squealing|noisy|screeching) brakes",
    ], "Why do brakes squeal when stopping?", ("brake_grind",)),
    _c("brake_grind", "Brakes Grinding", "symptom", "brakes", 3, 1.0, 1.0, [
        r"\bbrakes? grind", r"\bgrind\w* (?:when|while) (?:braking|stopping)", r"\bgrinding brakes",
    ], "Why do brakes grind?", ("brake_squeal", "grinding_noise")),
    _c("soft_pedal", "Soft or Spongy Brake Pedal", "symptom", "brakes", 3, 1.0, 1.0, [
        r"\b(?:soft|spongy|mushy|low) (?:brake )?pedal", r"\bbrake pedal (?:goes|going|sinks|sinking) (?:to the floor|down)",
        r"\bpedal (?:goes|sinks) to the floor",
    ], "What causes a soft or spongy brake pedal?"),
    _c("brake_vibration", "Steering Wheel Shakes When Braking", "symptom", "brakes", 3, 1.0, 1.0, [
        r"\b(?:shak|vibrat|pulsat|shudder|wobbl)\w* (?:when|while|during) (?:braking|stopping|i brake|you brake|applying the brakes)",
        r"\bpulsating (?:brake|pedal)", r"\bwarped rotors?", r"\bbrake (?:pedal )?(?:vibration|pulsation|shake|shudder)",
    ], "Why does the steering wheel or brake pedal shake when braking?", ("vibration_highway",)),
    _c("brake_pull", "Car Pulls When Braking", "symptom", "brakes", 3, 1.0, 1.0, [
        r"\bpull\w* (?:to one side |to the (?:left|right) )?(?:when|while) braking",
    ], "Why does a car pull to one side when braking?", ("pulls_to_side",)),
    _c("abs_light", "ABS Light On", "symptom", "brakes", 3, 1.0, 0.9, [r"\babs (?:light|warning)", r"\babs\b"], "What does an ABS warning light mean?"),
    _c("brake_light_warning", "Brake Warning Light On", "symptom", "brakes", 3, 1.0, 0.9, [r"\bbrake (?:warning )?light"], "What does a brake warning light on the dash mean?", ("abs_light",)),
    _c("brake_general", "Brake Problems", "general", "brakes", 1, 1.0, 0.8, [
        r"\bbrake (?:problem|issue|symptom|noise)s?", r"\bbrakes?\b",
    ], "What are the warning signs of brake problems?"),

    # ---------------------------------------------------------------- steering / vibration
    _c("death_wobble", "Death Wobble", "symptom", "suspension", 4, 1.0, 0.7, [r"\bdeath wobble"], "What causes death wobble in solid-axle vehicles?", ("vibration_highway",)),
    _c("vibration_highway", "Steering Wheel Shakes at Highway Speed", "symptom", "vibration", 3, 1.0, 1.0, [
        r"\b(?:shak|vibrat|wobbl)\w*\b.{0,25}\b(?:highway|high speeds?|at speed|\d{2} ?mph|freeway|over \d{2})",
        r"\bsteering wheel (?:shak|vibrat|wobbl)(?!\w* (?:when|while|during) (?:braking|stopping|i brake|you brake))",
    ], "Why does the steering wheel shake at highway speed?", ("brake_vibration", "vibration_accel", "death_wobble")),
    _c("vibration_accel", "Vibration When Accelerating", "symptom", "vibration", 3, 1.0, 1.0, [
        r"\b(?:shak|vibrat|shudder)\w* (?:when|while|during|on|under) accelerat",
    ], "Why does a car vibrate when accelerating?", ("vibration_highway", "torque_converter")),
    _c("pulls_to_side", "Car Pulls to One Side", "symptom", "suspension", 3, 1.0, 0.7, [
        r"\bpull\w* to (?:one side|the left|the right)", r"\b(?:car|vehicle|truck) pulls\b",
    ], "Why does a car pull to one side while driving?", ("brake_pull",)),
    _c("power_steering", "Power Steering Problems", "component", "steering", 3, 1.0, 0.8, [
        r"\bpower steering", r"\b(?:hard|heavy|stiff) (?:to )?steer",
    ], "Why is steering hard or noisy?", ("belt_squeal", "whining_noise")),
    _c("vibration_general", "Car Vibration", "general", "vibration", 1, 1.0, 0.8, [r"\bvibrat", r"\bshak(?:e|es|ing|y)\b"], "Where does car vibration come from?"),

    # ---------------------------------------------------------------- electrical
    _c("blown_fuse", "Fuse Keeps Blowing", "symptom", "electrical", 3, 1.0, 1.0, [
        r"\bfuses? (?:keeps? )?(?:blow|blowing|blown)", r"\bblown fuse", r"\bblows? (?:a )?fuse",
    ], "Why does a fuse keep blowing?", ("short_circuit",)),
    _c("short_circuit", "Finding an Electrical Short", "symptom", "electrical", 3, 1.0, 1.0, [
        r"\bshort(?:ed)? (?:circuit|to ground)", r"\bfind(?:ing)? (?:a |an )?(?:electrical )?short",
    ], "How do you find an electrical short?", ("blown_fuse", "bad_ground")),
    _c("bad_ground", "Bad Ground Symptoms", "symptom", "electrical", 3, 1.0, 1.0, [
        r"\b(?:bad|poor|loose|corroded) ground", r"\bground (?:wire|strap|connection|cable)s?",
    ], "What are the symptoms of a bad ground connection?", ("short_circuit", "dim_lights")),
    _c("dim_lights", "Headlights Dim or Flicker", "symptom", "electrical", 3, 1.0, 1.0, [
        r"\b(?:lights?|headlights?|dash(?:board)? lights?) (?:dim|dimming|flicker|flickering|pulsing)",
        r"\b(?:dim|dimming|flickering) (?:head)?lights",
    ], "Why do headlights dim or flicker?", ("alternator", "bad_ground", "not_charging")),
    _c("dash_lights_all", "All Dash Warning Lights On", "symptom", "electrical", 3, 1.0, 1.0, [
        r"\ball (?:the )?(?:dash|warning|dashboard) lights", r"\bdash(?:board)? lights (?:all )?(?:on|flicker|going crazy|came on)",
        r"\bchristmas tree",
    ], "Why do all the dashboard warning lights come on at once?", ("not_charging", "bad_ground")),
    _c("power_windows", "Power Window Not Working", "symptom", "electrical", 3, 0.9, 0.6, [
        r"\bpower windows?", r"\bwindow (?:won't|not|doesn't) (?:go up|go down|work|roll)",
    ], "Why won't a power window work?"),
    _c("electrical_general", "Car Electrical Problems", "general", "electrical", 1, 1.0, 0.8, [
        r"\belectrical (?:problem|issue|gremlin|fault|short|trouble)s?", r"\belectrical\b",
    ], "How do you approach car electrical problems systematically?"),

    # ---------------------------------------------------------------- fuel / air / ignition components
    _c("fuel_pump", "Bad Fuel Pump", "component", "fuel", 3, 1.0, 1.0, [r"\bfuel pumps?\b"], "How do you tell if a fuel pump is failing before replacing it?", ("cranks_no_start", "fuel_pressure", "loss_of_power")),
    _c("fuel_pressure", "Testing Fuel Pressure", "component", "fuel", 3, 1.0, 1.0, [r"\bfuel pressure"], "How do you test fuel pressure?", ("fuel_pump",)),
    _c("fuel_filter", "Clogged Fuel Filter", "component", "fuel", 3, 1.0, 0.8, [r"\bfuel filters?\b"], "What are the symptoms of a clogged fuel filter?", ("fuel_pump",)),
    _c("fuel_smell", "Gas Smell in or Around the Car", "symptom", "fuel", 3, 1.0, 1.0, [
        r"\b(?:gas|fuel|gasoline) (?:smell|odor)", r"\bsmells? (?:like )?(?:gas|fuel|gasoline)\b",
    ], "What causes a gas smell in or around a car?", ("evap",)),
    _c("fuel_injector", "Bad Fuel Injector", "component", "fuel", 3, 1.0, 1.0, [r"\b(?:fuel )?injectors?\b"], "How do you test a fuel injector?", ("misfire",)),
    _c("fuel_general", "Fuel System Problems", "general", "fuel", 1, 1.0, 0.8, [r"\bfuel (?:problem|issue|system|delivery)", r"\bfuel\b"], "How do you diagnose a fuel delivery problem?"),
    _c("vacuum_leak", "Vacuum Leak", "symptom", "engine", 3, 1.0, 1.0, [r"\bvacuum leaks?", r"\bsmoke test"], "How do you find a vacuum leak?", ("rough_idle", "obd_p0171")),
    _c("maf", "Bad MAF Sensor", "component", "engine", 3, 1.0, 1.0, [r"\bmaf\b", r"\bmass air ?flow"], "How do you tell if a mass airflow sensor is bad?", ("obd_p0101", "obd_p0171")),
    _c("o2_sensor", "Bad O2 Sensor", "component", "engine", 3, 1.0, 1.0, [r"\bo2 sensors?", r"\boxygen sensors?"], "How do you tell if an O2 sensor is actually bad?", ("catalytic",)),
    _c("catalytic", "Clogged Catalytic Converter", "component", "engine", 3, 1.0, 1.0, [
        r"\bcatalytic converters?", r"\bclogged cat\b", r"\bcat converters?",
    ], "How do you tell if a catalytic converter is clogged or failing?", ("obd_p0420", "loss_of_power")),
    _c("spark_plugs", "Bad Spark Plugs", "component", "ignition", 3, 1.0, 0.9, [r"\bspark plugs?"], "How do you tell if spark plugs are causing a problem?", ("misfire", "ignition_coil")),
    _c("ignition_coil", "Bad Ignition Coil", "component", "ignition", 3, 1.0, 1.0, [r"\bignition coils?", r"\bcoil packs?", r"\bbad coils?\b"], "How do you test an ignition coil?", ("misfire", "obd_p030x")),
    _c("throttle_body", "Dirty or Failing Throttle Body", "component", "engine", 3, 1.0, 0.9, [r"\bthrottle body", r"\belectronic throttle"], "What are the symptoms of a dirty or failing throttle body?", ("idle_surge", "rough_idle")),
    _c("crank_sensor", "Bad Crankshaft Position Sensor", "component", "engine", 3, 1.0, 1.0, [r"\bcrank(?:shaft)? (?:position )?sensor"], "What are the symptoms of a bad crankshaft position sensor?", ("cranks_no_start", "stalling")),
    _c("cam_sensor", "Bad Camshaft Position Sensor", "component", "engine", 3, 1.0, 1.0, [r"\bcam(?:shaft)? (?:position )?sensor"], "What are the symptoms of a bad camshaft position sensor?", ("crank_sensor",)),
    _c("egr", "EGR Valve Problems", "component", "engine", 3, 1.0, 0.9, [r"\begr\b"], "How do you test an EGR valve?", ("obd_p0401",)),
    _c("evap", "EVAP System Leak", "component", "engine", 3, 1.0, 0.9, [r"\bevap\b", r"\bpurge valve", r"\bgas cap\b"], "How do you find an EVAP leak?", ("obd_p0455", "obd_p0442", "fuel_smell")),

    # ---------------------------------------------------------------- smoke / fluids / smells
    _c("white_smoke", "White Smoke From Exhaust", "symptom", "engine", 3, 1.0, 1.0, [r"\bwhite smoke"], "What does white exhaust smoke mean?", ("coolant_loss", "head_gasket")),
    _c("blue_smoke", "Blue Smoke From Exhaust", "symptom", "engine", 3, 1.0, 1.0, [r"\bblue smoke"], "What does blue exhaust smoke mean?", ("oil_consumption",)),
    _c("black_smoke", "Black Smoke From Exhaust", "symptom", "engine", 3, 1.0, 1.0, [r"\bblack smoke"], "What does black exhaust smoke mean?"),
    _c("smoke_general", "Smoke From the Exhaust", "symptom", "engine", 2, 1.0, 0.9, [
        r"\b(?:gray|grey) smoke", r"\bsmoke (?:from|coming from|out of) (?:the )?(?:exhaust|tailpipe|engine|hood)", r"\bsmok(?:es|ing) (?:on|at) (?:start|startup)",
    ], "What does exhaust smoke color tell you?", ("white_smoke", "blue_smoke", "black_smoke")),
    _c("oil_consumption", "Engine Burning Oil", "symptom", "engine", 3, 1.0, 1.0, [r"\b(?:burning|losing|using|consuming|eating) oil", r"\boil consumption"], "Why does an engine burn or lose oil?", ("blue_smoke", "oil_leak")),
    _c("oil_leak", "Oil Leak", "symptom", "engine", 3, 1.0, 0.9, [r"\boil leaks?", r"\bleaking oil"], "How do you find where an oil leak is coming from?", ("oil_consumption",)),
    _c("oil_pressure", "Oil Pressure Light On", "symptom", "engine", 3, 1.0, 1.0, [r"\boil (?:pressure )?(?:light|warning)", r"\blow oil pressure"], "What does an oil pressure warning mean?"),
    _c("burning_smell", "Burning Smell From the Car", "symptom", "smell", 3, 1.0, 1.0, [r"\bburning smell", r"\bsmells? (?:like )?burning"], "What causes a burning smell from a car?"),
    _c("sweet_smell", "Sweet Smell From the Vents", "symptom", "smell", 3, 1.0, 1.0, [r"\bsweet smell", r"\bsmells? (?:like )?(?:syrup|maple|antifreeze|coolant)"], "What does a sweet smell from the vents mean?", ("coolant_loss", "no_heat")),
    _c("rotten_egg_smell", "Rotten Egg Smell", "symptom", "smell", 3, 1.0, 1.0, [r"\brotten eggs?", r"\bsulfur smell"], "What causes a rotten egg smell from a car?", ("catalytic",)),
)

BY_ID = {c.id: c for c in CONCEPTS}

# Standard SAE J2012 generic code descriptions, used only to label working titles of code clusters.
CODE_DESCRIPTIONS = {
    "P0101": "Mass Air Flow Sensor Range/Performance",
    "P0128": "Coolant Temperature Below Thermostat Regulating Temperature",
    "P0171": "System Too Lean (Bank 1)",
    "P0172": "System Too Rich (Bank 1)",
    "P0174": "System Too Lean (Bank 2)",
    "P0300": "Random/Multiple Cylinder Misfire Detected",
    "P0401": "Exhaust Gas Recirculation Flow Insufficient",
    "P0420": "Catalyst System Efficiency Below Threshold (Bank 1)",
    "P0430": "Catalyst System Efficiency Below Threshold (Bank 2)",
    "P0440": "Evaporative Emission System Malfunction",
    "P0442": "Evaporative Emission System Small Leak Detected",
    "P0455": "Evaporative Emission System Large Leak Detected",
    "P0456": "Evaporative Emission System Very Small Leak Detected",
    "P0500": "Vehicle Speed Sensor",
    "P0505": "Idle Air Control System",
}
CODE_RELATED = {
    "P0300": ("misfire", "obd_p030x", "rough_idle", "cel_flashing"), "P030X": ("misfire", "obd_p0300", "ignition_coil", "spark_plugs"),
    "P0420": ("catalytic", "o2_sensor", "obd_p0430"), "P0430": ("catalytic", "o2_sensor", "obd_p0420"),
    "P0171": ("vacuum_leak", "maf", "obd_p0174"), "P0174": ("vacuum_leak", "maf", "obd_p0171"),
    "P0442": ("evap", "obd_p0455", "obd_p0456"), "P0455": ("evap", "obd_p0442", "obd_p0456"), "P0456": ("evap", "obd_p0442", "obd_p0455"),
    "P0101": ("maf",), "P0401": ("egr",), "P0128": ("thermostat",),
}
CODE_RE = re.compile(r"\b([pbcu][0-3][0-9a-f]{3})\b")


def code_concept(code: str) -> Concept:
    """OBD2 codes each get their own cluster; P0301-P0312 (single-cylinder misfire) share one."""
    code = code.upper()
    key = "P030X" if re.fullmatch(r"P030[1-9]|P031[0-2]", code) else code
    if key == "P030X":
        desc, label = "Single-Cylinder Misfire", "Code P0301-P0308: Single-Cylinder Misfire"
        title = "P0301-P0308 Misfire Codes: What to Check Before You Replace Parts"
    else:
        desc = CODE_DESCRIPTIONS.get(key, "")
        label = f"Code {key}" + (f": {desc}" if desc else "")
        title = f"{key} Code: What to Check Before You Replace Parts"
    question = (f"What does OBD2 code {key} ({desc}) mean, and what should be checked before replacing parts?" if desc
                else f"What does OBD2 code {key} mean, and what should be checked before replacing parts?")
    return _c(f"obd_{key.lower()}", label, "code", "codes", 4, 1.0, 1.0, [], question, CODE_RELATED.get(key, ()), title)


# ---------------------------------------------------------------- title normalization and helpers

_CONTRACTIONS = {"wont": "won't", "doesnt": "doesn't", "didnt": "didn't", "isnt": "isn't", "wouldnt": "wouldn't", "cant": "can't", "dont": "don't", "whats": "what's"}
OFF_TOPIC = tuple(re.compile(p) for p in (
    r"\bunboxing\b", r"\b(?:product )?review\b", r"\btop \d+ (?:best|cheapest|scanners?|tools?|cars?|trucks?|suvs?)\b", r"\bbest\b.{0,30}\b(?:scanners?|tools?|batter(?:y|ies)|to buy|brands?|for the money)\b",
    r"\bfor sale\b", r"\bprank\b", r"\blyrics?\b", r"\bsong\b", r"\bcompilation\b", r"\b(?:gta|roblox|minecraft|beamng|fortnite|forza)\b",
    r"\bfunny moments\b", r"\bmeme\b",
    # not cars/light trucks: small engines, powersports, RV house systems
    r"\b(?:lawn ?mowers?|riding mowers?|mowers?|chainsaws?|generators?|motorcycles?|harley|dirt ?bikes?|atvs?|utvs?|boats?|outboards?|golf carts?|motorhomes?|rv|campers?|weed ?eaters?|snow ?blowers?|tractors?|scooters?)\b",
))
MAKES = (
    "ford", "chevy", "chevrolet", "toyota", "honda", "nissan", "dodge", "ram", "jeep", "gmc", "hyundai", "kia", "subaru", "bmw", "mercedes",
    "benz", "audi", "vw", "volkswagen", "mazda", "lexus", "acura", "infiniti", "chrysler", "buick", "cadillac", "mitsubishi", "volvo", "mini",
    "tesla", "lincoln", "pontiac", "saturn", "scion", "porsche", "land rover", "range rover", "jaguar", "fiat", "suzuki", "isuzu",
    "f150", "f-150", "f250", "f-250", "silverado", "sierra", "tahoe", "camry", "corolla", "civic", "accord", "altima", "sentra",
    "crv", "cr-v", "rav4", "tacoma", "tundra", "wrangler", "cherokee", "explorer", "escape", "fusion", "focus", "mustang", "malibu",
    "impala", "equinox", "elantra", "sonata", "optima", "outback", "forester", "jetta", "passat", "prius", "odyssey", "pilot",
    "durango", "charger", "challenger", "caravan", "duramax", "powerstroke", "cummins", "ecoboost", "hemi",
)
_MAKE_RE = re.compile(r"\b(?:" + "|".join(re.escape(m) for m in MAKES) + r")\b")
_YEAR_RE = re.compile(r"\b(?:19[89]\d|20[0-3]\d)\b|\b(?:19[89]\d|20[0-3]\d)[- ](?:19[89]\d|20[0-3]\d|\d{2})\b")
DIAGNOSTIC_RE = re.compile(
    r"\b(?:symptoms?|signs?|causes?|why|diagnos\w*|test\w*|check\w*|troubleshoot\w*|reasons?|problems?|how to (?:fix|find|tell|know)|what (?:causes|does|it means)|fix(?:ed|ing)?)\b"
)


def normalize(title: str) -> str:
    t = html.unescape(title).lower()
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = re.sub(r"\ba/c\b|\ba\.c\.", "ac", t)
    t = t.replace("&", " and ")
    t = re.sub(r"\b(" + "|".join(_CONTRACTIONS) + r")\b", lambda m: _CONTRACTIONS[m.group(1)], t)
    t = re.sub(r"\bwon t\b", "won't", t)
    return re.sub(r"\s+", " ", t).strip()


def is_off_topic(title: str) -> bool:
    t = normalize(title)
    return any(p.search(t) for p in OFF_TOPIC)


def is_vehicle_specific(title: str) -> bool:
    t = normalize(title)
    return bool(_MAKE_RE.search(t) or _YEAR_RE.search(t))


def has_diagnostic_intent(title: str) -> bool:
    return bool(DIAGNOSTIC_RE.search(normalize(title)))


@dataclass
class Match:
    concept: Concept
    phrase: str
    position: int


def all_matches(title: str) -> list[Match]:
    t = normalize(title)
    out: list[Match] = []
    for m in CODE_RE.finditer(t):
        out.append(Match(code_concept(m.group(1)), m.group(1).upper(), m.start()))
    for concept in CONCEPTS:
        best = None
        for pat in concept.compiled:
            m = pat.search(t)
            if m and (best is None or m.start() < best.start()):
                best = m
        if best:
            out.append(Match(concept, best.group(0).strip(" ,"), best.start()))
    return out


def classify(title: str) -> Match | None:
    """Single most specific concept for a title (earliest match breaks ties), or None."""
    matches = all_matches(title)
    if not matches:
        return None
    return sorted(matches, key=lambda m: (-m.concept.specificity, m.position))[0]


def concept_by_id(concept_id: str) -> Concept | None:
    if concept_id in BY_ID:
        return BY_ID[concept_id]
    if concept_id.startswith("obd_"):
        code = concept_id[4:].upper()
        return code_concept("P0301" if code == "P030X" else code)
    return None


def are_related(a: str, b: str) -> bool:
    ca, cb = concept_by_id(a), concept_by_id(b)
    return bool((ca and b in ca.related) or (cb and a in cb.related))
