"""Live and upcoming two-way moneylines: conservative book consensus versus Polymarket US."""
import json
import math
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo
import requests
from scanner import API, ScannerError, request_json, price, required_env


def stamp(value):
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return d if d.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def norm(value):
    return ''.join(c for c in value.lower() if c.isalnum())


def discover(now, market_type='moneyline'):
    found = {}
    for offset in range(0, 1500 if market_type == 'spreads' else 20000, 500):
        data = request_json(requests.get, API + '/markets', 'Polymarket US', params={
            'active': 'true', 'closed': 'false', 'categories': 'sports',
            'marketTypes': market_type,
            'orderBy': 'id', 'orderDirection': 'desc', 'limit': 500, 'offset': offset})
        rows = data.get('markets') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ScannerError('Unexpected market discovery response')
        for m in rows:
            start = stamp(m.get('gameStartTime'))
            if (start and now - timedelta(hours=8) < start < now + timedelta(hours=48)
                    and m.get('marketType') == market_type and m.get('active')
                    and not m.get('closed') and not m.get('hidden')
                    and m.get('status') == 'MARKET_STATUS_OPEN'):
                found[m['id']] = m
        if len(rows) < 500:
            return list(found.values())
    if market_type == 'spreads':
        return list(found.values())  # optional bounded discovery, never counted as full coverage
    raise ScannerError('Market discovery pagination limit reached; coverage incomplete')


def consensus(event, now):
    """Remove each book's margin; require three independent fresh two-way books."""
    home, away = norm(event['home_team']), norm(event['away_team'])
    live = bool(stamp(event.get('commence_time')) and stamp(event['commence_time']) <= now)
    max_age = 60 if live else 300
    books = {}
    for book in event.get('bookmakers', []):
        for market in book.get('markets', []):
            if market.get('key') != 'h2h':
                continue
            updated = stamp(market.get('last_update') or book.get('last_update'))
            if not updated or not -15 <= (now - updated).total_seconds() <= max_age:
                continue
            outcomes = market.get('outcomes', [])
            if len(outcomes) != 2:
                continue  # Three-way soccer and draw rules need separate matching.
            try:
                odds = {norm(o['name']): float(o['price']) for o in outcomes}
                if set(odds) != {home, away} or not all(math.isfinite(p) and p > 1 for p in odds.values()):
                    continue
                raw = {k: 1 / v for k, v in odds.items()}
                total = sum(raw.values())
                if not .98 <= total <= 1.20:
                    continue
                books[book['key']] = {k: v / total for k, v in raw.items()}
            except (KeyError, ValueError, TypeError):
                continue
    if len(books) < 3:
        return None
    values = [v[home] for v in books.values()]
    if max(values) - min(values) > .08:
        return None
    p = statistics.median(values)
    return {home: p, away: 1 - p}, len(books)


# College feeds use different school names. Strip only known NCAA nicknames,
# preserve the complete school identifier, and reject ambiguous bare names.
COLLEGE_MASCOTS = sorted({
 'Bulldogs','Eagles','Keydets','Spartans','Red Storm','Lions','Owls','Wildcats','Huskies','Trojans',
 'Tigers','Wolf Pack','Wolfpack','Broncos','Rebels','Dons','Bears','Golden Bears','Bruins','Ducks',
 'Beavers','Cardinal','Cougars','Utes','Buffaloes','Sun Devils','Aggies','Lobos','Aztecs','Rams',
 'Falcons','Cowboys','Horned Frogs','Longhorns','Sooners','Red Raiders','Jayhawks','Cyclones',
 'Mountaineers','Bearcats','Knights','Golden Knights','Bison','Bulls','Hokies','Cavaliers',
 'Blue Devils','Tar Heels','Demon Deacons','Yellow Jackets','Seminoles','Hurricanes','Orange',
 'Fighting Irish','Panthers','Cardinals','Boilermakers','Hoosiers','Fighting Illini','Wolverines',
 'Buckeyes','Nittany Lions','Scarlet Knights','Terrapins','Hawkeyes','Badgers','Golden Gophers',
 'Cornhuskers','Volunteers','Commodores','Crimson Tide','Razorbacks','Gamecocks','Gators',
 'Rebels','Musketeers','Friars','Hoyas','Bluejays','Golden Eagles','Blue Demons','Pirates',
 'Gaels','Saints','Billikens','Flyers','Explorers','Colonials','Revolutionaries','Minutemen',
 'Dukes','Spiders','Bonnies','Patriots','Rockets','RedHawks','Zips','Bobcats','Golden Flashes',
 'Chippewas','Huskers','Mavericks','Jaguars','Titans','Vikings','Penguins','Noreasters',
 'Raiders','Crusaders','Flames','Purple Aces','Sycamores','Salukis','Redbirds','Racers','Braves',
 'Bears','Bison','Jackrabbits','Coyotes','Fighting Hawks','Fighting Scots','Leathernecks',
 'Tommies','Antelopes','Lumberjacks','Thunderbirds','Trailblazers',
 'Grizzlies','Grizz','Bengals','Vandals','Hornets','Bobcats','Roadrunners','Anteaters',
 'Highlanders','Matadors','Gauchos','Rainbow Warriors','Beach','Tritons','Mustangs','Toreros',
 'Waves','Pilots','Zags','Toros','49ers','Mean Green','Blazers','Shockers','Green Wave','Tigers',
 'Golden Hurricane','Runners','Bearkats','Owls','Hilltoppers','Blue Raiders','Miners',
 'Monarchs','Dukes','Thundering Herd','Chanticleers','Warhawks','Ragin Cajuns','Red Wolves',
 'Trojans','Eagles','Golden Panthers','Jaspers','Peacocks','Stags','Red Foxes','Broncs',
 'Purple Eagles','Golden Griffins','Saint Peters','Bobcats','Terriers','Black Bears','Great Danes',
 'River Hawks','Catamounts','Retrievers','Seawolves','Bearcats','Black Knights','Midshipmen',
 'Mountain Hawks','Bison','Raiders','Greyhounds','Lafayette Leopards','Leopards','Crimson',
 'Big Red','Quakers','Tigers','Big Green','Bulldogs','Bears','Lions','Bulldogs','Dolphins',
 'Ospreys','Hatters','Governors','Lions','Royals','Sugar Bears','Colonels','Screaming Eagles',
 'Eagles','Buccaneers','Mocs','Paladins','Spartans','Terriers','Runnin Bulldogs','Keydets',
 'Runnin Utes','Running Rebels','Runnin Rebels','Fighting Camels','Seahawks','Phoenix',
 'Pride','Dragons','Tribe','Aggies','Cougars','Bulldogs','Hampton Pirates','Tigers','Bears',
 'Eagles','Wildcats','Red Flash','Blue Devils','Sharks','Knights','Pioneers','Dolphins',
 'Hawks','Skyhawks','Lancers','Bison','Hornets','Eagles','Bulldogs','Rattlers','Wildcats',
 'Delta Devils','Golden Lions','Panthers','Braves','Tigers','Jaguars','Privateers',
 'Islanders','Cardinals','Cowboys','Demons','Lions','Colonels','Vaqueros','Texans',
 'Warriors','Redhawks','Red Wolves','Blue Hens','Bears','Eagles','Ospreys','Norse',
 'Golden Grizzlies','Wolverines','Fighting Leathernecks','Fighting Sioux','Thunderbirds',
 'Blue Hose','Paladins','Runnin Bulldogs','Rams','Explorers'
},key=lambda v:len(norm(v)),reverse=True)
COLLEGE_ALIASES = {
 'usc':'southerncalifornia','southerncal':'southerncalifornia','unlv':'nevadalasvegas',
 'ucla':'californialosangeles','ucberkeley':'california','cal':'california',
 'uconn':'connecticut','umass':'massachusetts','umasslowell':'massachusettslowell',
 'lsu':'louisianastate','smu':'southernmethodist','tcu':'texaschristian',
 'byu':'brighamyoung','vcu':'virginiacommonwealth','uab':'alabamabirmingham',
 'ucf':'centralflorida','usf':'southflorida','utep':'texaselpaso','utsa':'texassanantonio',
 'fau':'floridaatlantic','fiu':'floridainternational','unc':'northcarolina',
 'uncw':'northcarolinawilmington','uncgreensboro':'northcarolinagreensboro',
 'uncg':'northcarolinagreensboro','ncstate':'northcarolinastate',
 'penn':'pennsylvania','pitt':'pittsburgh','olemiss':'mississippi','miamifl':'miamiflorida',
 'miamioh':'miamiohio','miamiofohio':'miamiohio','stjohns':'saintjohns',
 'stjosephs':'saintjosephs','stbonaventure':'saintbonaventure',
 'stlouis':'saintlouis','stmarys':'saintmarys','stthomas':'saintthomas',
 'lmu':'loyolamarymount','loyolachicago':'loyolaillinoischicago','loyolaillinois':'loyolaillinoischicago',
 'sdsu':'sandiegostate','ucsb':'californiasantabarbara','ucirvine':'californiairvine',
 'ucdavis':'californiadavis','ucriverside':'californiariverside',
 'ucsd':'californiasandiego','csun':'calstatenorthridge','csuf':'calstatefullerton',
 'fresnostate':'calstatefresno','sanfrancisco':'sanfrancisco','vmi':'virginiamilitaryinstitute',
 'liu':'longislanduniversity','iupui':'indianapolis','iuindy':'indianapolis',
 'omaha':'nebraskaomaha','nebraskaomaha':'nebraskaomaha','milwaukee':'wisconsinmilwaukee',
 'greenbay':'wisconsingreenbay','umbc':'marylandbaltimorecounty','purduefortwayne':'purduefortwayne',
 'utrgv':'texasriograndevalley','fgcu':'floridagulfcoast','appstate':'appalachianstate',
 'etsu':'easttennesseestate','mtsu':'middletennesseestate','sfa':'stephenfaustin',
 'southeastmissouristate':'southeastmissouristate','semostate':'southeastmissouristate',
 'semo':'southeastmissouristate','siue':'southernillinoisedwardsville',
 'siu':'southernillinois','sacstate':'sacramentostate','calpoly':'calpoly',
 'hawaii':'hawaii','hawaiiatmanoa':'hawaii','longbeachstate':'calstatelongbeach',
 'calstatelongbeach':'calstatelongbeach','csbakersfield':'calstatebakersfield',
 'csub':'calstatebakersfield','calstbakersfield':'calstatebakersfield',
 'newmexicost':'newmexicostate','texasam':'texasam','texasaandm':'texasam',
 'mcneese':'mcneesestate','mcneesestate':'mcneesestate',
}
AMBIGUOUS_COLLEGE = {'miami','loyola','saintfrancis','stfrancis','sfu','asu','usu','osu','msu','sjsu','ut','isu','uc','ua','calstate','state','washingtonstateuniversity'}

def school_key(value):
    name = norm(value)
    for mascot in COLLEGE_MASCOTS:
        suffix = norm(mascot)
        if name.endswith(suffix) and len(name) > len(suffix)+2:
            # Require a word boundary in the original spelling to avoid e.g. nicknames
            # that occur inside a school name.
            words = value.lower().split()
            for i in range(1,len(words)):
                if norm(' '.join(words[i:])) == suffix:
                    name = norm(' '.join(words[:i]))
                    break
            else:
                continue
            break
    if name == 'miami':
        if norm(value).endswith('hurricanes'):
            name = 'miamiflorida'
        elif norm(value).endswith('redhawks'):
            name = 'miamiohio'
    if name in AMBIGUOUS_COLLEGE:
        return None
    return COLLEGE_ALIASES.get(name,name) if len(name)>=3 else None

def school_match(side, reference):
    key = school_key(reference)
    if not key:
        return False
    team = side.get('team') or {}
    return any(school_key(v)==key for v in (team.get('name'),team.get('alias')) if isinstance(v,str) and v)

def match(market, events):
    sides = market.get('marketSides', [])
    if len(sides) != 2 or not all(s.get('tradable') for s in sides):
        return None
    # Explicit team identity only. No substring or fuzzy matching.
    college = market_league(market) in COLLEGE_CODES
    nfl = market_league(market) in {'nfl', 'americanfootball_nfl'}
    names = [({identity} if (identity := nfl_identity(s.get('team') or {})) else set())
             if nfl else team_names(s.get('team') or {}) for s in sides]
    if ((not college and (not all(names) or names[0] & names[1]))
            or {s.get('long') for s in sides} != {True, False}):
        return None
    start = stamp(market.get('gameStartTime'))
    if not start:
        return None
    matches = []
    for e in events:
        et = stamp(e.get('commence_time'))
        home,away = norm(e['home_team']),norm(e['away_team'])
        if not et or not home or not away or home == away or abs((et-start).total_seconds()) > 900:
            continue
        if college:
            forward = school_match(sides[0],e['home_team']) and school_match(sides[1],e['away_team'])
            reverse = school_match(sides[0],e['away_team']) and school_match(sides[1],e['home_team'])
            if forward != reverse:
                matches.append(e)
        else:
            if nfl:
                home, away = NFL_ALIASES.get(home), NFL_ALIASES.get(away)
            if home and away and home != away and ((home in names[0] and away in names[1]) or (away in names[0] and home in names[1])):
                matches.append(e)
    return matches[0] if len(matches) == 1 else None


# Exact NFL franchise names and unique nicknames only; never guess from a city.
NFL_FRANCHISES = (
    'Arizona Cardinals', 'Atlanta Falcons', 'Baltimore Ravens', 'Buffalo Bills',
    'Carolina Panthers', 'Chicago Bears', 'Cincinnati Bengals', 'Cleveland Browns',
    'Dallas Cowboys', 'Denver Broncos', 'Detroit Lions', 'Green Bay Packers',
    'Houston Texans', 'Indianapolis Colts', 'Jacksonville Jaguars', 'Kansas City Chiefs',
    'Las Vegas Raiders', 'Los Angeles Chargers', 'Los Angeles Rams', 'Miami Dolphins',
    'Minnesota Vikings', 'New England Patriots', 'New Orleans Saints', 'New York Giants',
    'New York Jets', 'Philadelphia Eagles', 'Pittsburgh Steelers', 'San Francisco 49ers',
    'Seattle Seahawks', 'Tampa Bay Buccaneers', 'Tennessee Titans', 'Washington Commanders',
)
NFL_ALIASES = {norm(alias): norm(name) for name in NFL_FRANCHISES
               for alias in (name, name.rsplit(' ', 1)[-1])}
NFL_ALIASES.update({'lachargers': 'losangeleschargers', 'larams': 'losangelesrams',
                    'nygiants': 'newyorkgiants', 'nyjets': 'newyorkjets',
                    'kcchiefs': 'kansascitychiefs'})

def nfl_identity(team):
    candidates = {NFL_ALIASES[norm(value)] for value in (team.get('name'), team.get('alias'))
                  if isinstance(value, str) and norm(value) in NFL_ALIASES}
    return next(iter(candidates)) if len(candidates) == 1 else None


def team_names(team):
    # Full names or explicit full-name aliases only; never guess from abbreviations.
    values = [team.get('name'),team.get('alias')]
    return {norm(v) for v in values if isinstance(v,str) and len(norm(v)) >= 5 and
            (v == team.get('name') or len(v.split()) >= 2)}


def event_team(side,event):
    league = str((side.get('team') or {}).get('league','')).strip().lower()
    if league in {'nfl', 'americanfootball_nfl'}:
        identity = nfl_identity(side.get('team') or {})
        candidates = {norm(n) for n in (event['home_team'],event['away_team'])
                      if identity and NFL_ALIASES.get(norm(n)) == identity}
    elif league in COLLEGE_CODES:
        candidates = {norm(n) for n in (event['home_team'],event['away_team']) if school_match(side,n)}
    else:
        candidates = team_names(side.get('team') or {}) & {norm(event['home_team']),norm(event['away_team'])}
    return next(iter(candidates)) if len(candidates) == 1 else None


def spread_consensus(market, event, now):
    """Same teams, same handicap, full game incl. OT; half-points only (no push)."""
    if (market.get('sportsMarketType') != 'basketball_team_full_game_spread'
            or 'overtime is included if played' not in str(market.get('description', '')).lower()
            or market_league(market) not in COLLEGE_CODES | {'nba'}):
        return None
    try:
        long_line = float(market['line'])
        if not math.isfinite(long_line) or abs(long_line) % 1 != .5:
            return None
        lines = {}
        for side in market['marketSides']:
            identity = event_team(side, event)
            point = float(side['description'])
            if not identity or identity in lines or point != (long_line if side['long'] else -long_line):
                return None
            lines[identity] = point
    except (TypeError, ValueError, KeyError):
        return None
    home, away = norm(event['home_team']), norm(event['away_team'])
    if set(lines) != {home, away}:
        return None
    live = stamp(event['commence_time']) <= now
    age = 60 if live else 300
    books = {}
    for book in event.get('bookmakers', []):
        for m in book.get('markets', []):
            t = stamp(m.get('last_update') or book.get('last_update'))
            if m.get('key') != 'spreads' or not t or not -15 <= (now-t).total_seconds() <= age:
                continue
            rows = m.get('outcomes', [])
            if len(rows) != 2:
                continue
            try:
                if {norm(o['name']):float(o['point']) for o in rows} != lines:
                    continue
                dec = {norm(o['name']):float(o['price']) for o in rows}
                if not all(math.isfinite(v) and v > 1 for v in dec.values()):
                    continue
                total = sum(1/v for v in dec.values())
                if .98 <= total <= 1.20:
                    books[book['key']] = (1/dec[home])/total
            except (KeyError, ValueError, TypeError):
                continue
    values = list(books.values())
    if len(values) < 3 or max(values)-min(values) > .08:
        return None
    p = statistics.median(values)
    return {home:p, away:1-p}, len(values)


def format_side(p):
    return p['team'] + (f" {p['point']:+g} vs {p['opponent']}" if 'point' in p
                        else f" ML vs {p['opponent']}")


def evaluate(m, bbo, event, now, min_edge=.02, diagnostics=None):
    def reject(reason):
        if diagnostics is not None:
            diagnostics[reason] = diagnostics.get(reason, 0) + 1
        return []
    live = bool(stamp(event.get('commence_time')) and stamp(event['commence_time']) <= now)
    if live:
        sample = stamp((bbo.get('lastPriceSample') or {}).get('ts'))
        if not sample or not -15 <= (now-sample).total_seconds() <= 30:
            return reject('stale live exchange sample')
    is_spread = m.get('marketType') == 'spreads'
    fair = spread_consensus(m, event, now) if is_spread else consensus(event, now)
    if not fair:
        return reject('unverified book consensus')
    if bbo.get('state') != 'MARKET_STATE_OPEN':
        return reject('exchange market closed')
    bid, ask = price(bbo.get('bestBid')), price(bbo.get('bestAsk'))
    if bid is None or ask is None or bid > ask or ask - bid > .04:
        return reject('invalid or wide exchange quote')
    try:
        theta = float(m['feeCoefficient'])
        if not math.isfinite(theta) or not 0 <= theta <= .15:
            return reject('unknown or invalid fees')
    except (KeyError, ValueError, TypeError):
        return reject('unknown or invalid fees')
    picks = []
    for side in m['marketSides']:
        cost = float(ask if side['long'] else 1 - bid)
        name = side['team']['name']
        identity = event_team(side,event)
        if identity not in fair[0]:
            return reject('unverified team identity')
        p = fair[0][identity]
        fee = theta * cost * (1 - cost)
        # Reserve a further cent per contract for slippage/fee rounding.
        edge = p - cost - fee - .01
        if .10 <= cost <= .90 and edge >= min_edge:
            low, high = 0., 1.
            for _ in range(32):
                mid = (low + high) / 2
                if p - mid - theta * mid * (1-mid) - .01 >= .02:
                    low = mid
                else:
                    high = mid
            try:
                tick = float(m.get('orderPriceMinTickSize') or .01)
                if not math.isfinite(tick) or not .001 <= tick <= .05:
                    return reject('invalid tick size')
            except (TypeError, ValueError):
                return reject('invalid tick size')
            limit = round(math.floor(low / tick) * tick, 6)
            picks.append({'id': str(m['id']) + ':' + str(side['long']), 'slug': m['slug'],
                          'team': name, 'opponent': event['away_team'] if identity == norm(event['home_team']) else event['home_team'],
                          'start': event['commence_time'], 'cost': cost, 'limit': limit,
                          'fair': p, 'edge': edge, 'books': fair[1],
                          **({'point': float(side['description'])} if is_spread else {})})
    if not picks:
        return reject('price band or edge rules')
    return picks


def credit_budget(usage, now):
    """Pace a 500-credit free plan: 14 credits accrue per UTC calendar day."""
    used = usage.get('x-requests-used')
    remaining = usage.get('x-requests-remaining')
    if not isinstance(used, int) or not isinstance(remaining, int):
        return 0
    return max(0, min(remaining, 14 * now.astimezone(timezone.utc).day - used))


# Explicit aliases; never infer a women's competition from an ambiguous title.
NBA = 'NBA'
COLLEGE = "MEN'S COLLEGE BASKETBALL"
SOCCER = "MEN'S SOCCER"
NFL = 'NFL'
GROUPS = (NFL, COLLEGE, SOCCER, NBA)
TWO_WAY_GROUPS = (NFL, COLLEGE, NBA)
COLLEGE_CODES = {'ncaab','cbb','ncaamb','ncaam','ncaab_d1','ncaab_d2','ncaab_d3',
                 'ncaad1','ncaad2','ncaad3','naia','njcaa'}
SOCCER_ALIASES = {
 'epl':'soccer_epl','mls':'soccer_usa_mls','laliga':'soccer_spain_la_liga',
 'll':'soccer_spain_la_liga','bundesliga':'soccer_germany_bundesliga','bun':'soccer_germany_bundesliga',
 'seriea':'soccer_italy_serie_a','sea':'soccer_italy_serie_a','ligue1':'soccer_france_ligue_one',
 'fl1':'soccer_france_ligue_one','ucl':'soccer_uefa_champs_league','uel':'soccer_uefa_europa_league',
 'uecl':'soccer_uefa_europa_conference_league','ligamx':'soccer_mexico_ligamx',
 'mex':'soccer_mexico_ligamx','efl':'soccer_efl_champ','eflc':'soccer_efl_champ',
 'fa':'soccer_fa_cup','eredivisie':'soccer_netherlands_eredivisie',
 'jleague':'soccer_japan_j_league','j1':'soccer_japan_j_league','kleague':'soccer_korea_kleague1',
 'spl':'soccer_spl','saudi':'soccer_saudi_arabia_pro_league','sau':'soccer_saudi_arabia_pro_league',
 'bra':'soccer_brazil_campeonato','arg':'soccer_argentina_primera_division',
 'por':'soccer_portugal_primeira_liga','tur':'soccer_turkey_super_league',
 'lib':'soccer_conmebol_copa_libertadores','sud':'soccer_conmebol_copa_sudamericana',
 'fifa':'soccer_fifa_world_cup','worldcup':'soccer_fifa_world_cup',
 'aleague':'soccer_australia_aleague','bel':'soccer_belgium_first_div',
 'den':'soccer_denmark_superliga','gre':'soccer_greece_super_league',
 'pol':'soccer_poland_ekstraklasa','sui':'soccer_switzerland_superleague',
 'swe':'soccer_sweden_allsvenskan','nor':'soccer_norway_eliteserien',
 'copa':'soccer_spain_copa_del_rey','cdr':'soccer_spain_copa_del_rey',
 'dfb':'soccer_germany_dfb_pokal','fra2':'soccer_france_ligue_two','bundesliga2':'soccer_germany_bundesliga2',
 'serie_b':'soccer_italy_serie_b','laliga2':'soccer_spain_segunda_division'
}


def soccer_key(key):
    key = key.lower()
    return (key.startswith('soccer_') and not any(x in key for x in
            ('women','female','frauen','nwsl','_wsl','liga_f','_winner','_outright')))


def market_league(m):
    leagues = {str((side.get('team') or {}).get('league','')).strip().lower()
               for side in m.get('marketSides', [])}
    leagues.discard('')
    return next(iter(leagues)) if len(leagues) == 1 else ''


def league_mapping(catalog):
    """All provider-supported men's soccer keys plus unique exact aliases."""
    mapping = dict(SOCCER_ALIASES)
    choices = {}
    for row in catalog:
        key = str(row.get('key',''))
        if not soccer_key(key):
            continue
        for alias in (key, row.get('title',''), key.removeprefix('soccer_')):
            if alias:
                choices.setdefault(norm(alias), set()).add(key)
    for alias, keys in choices.items():
        if len(keys) == 1:
            mapping.setdefault(alias, next(iter(keys)))
    return {norm(k):v for k,v in mapping.items()}


def classify_market(m, mapping):
    league = market_league(m)
    if league in {'nfl', 'americanfootball_nfl'}:
        return NFL, 'americanfootball_nfl'
    if league == 'nba':
        return NBA, 'basketball_nba'
    if league in COLLEGE_CODES:
        # Separate lower divisions are not assumed to be offered by the odds provider.
        return COLLEGE, 'basketball_ncaab' if league in {'ncaab','cbb','ncaamb','ncaam','ncaab_d1','ncaad1'} else None
    key = mapping.get(norm(league))
    if key and soccer_key(key):
        return SOCCER, key
    return None, None


def choose_leagues(scoped, active_keys, now, cursor):
    available = {group: set() for group in GROUPS}
    for m, group, key in scoped:
        if key in active_keys:
            available[group].add(key)
    chosen = []
    next_cursor = cursor
    for group in GROUPS:
        keys = sorted(available[group])
        if not keys:
            continue
        if group == SOCCER:
            chosen.append(keys[cursor % len(keys)])
            next_cursor = cursor + 1
        else:
            chosen.append(keys[0])
    return chosen, next_cursor


def soccer_consensus(event, now):
    """Independent regulation 1X2 consensus; not an exchange entry or comparison."""
    home, away = norm(event['home_team']), norm(event['away_team'])
    expected = {home, away, 'draw'}
    if len(expected) != 3:
        return None
    start = stamp(event.get('commence_time'))
    if not start:
        return None
    max_age = 60 if start <= now else 300
    books = {}
    for book in event.get('bookmakers', []):
        for market in book.get('markets', []):
            if market.get('key') != 'h2h':
                continue
            updated = stamp(market.get('last_update') or book.get('last_update'))
            if not updated or not -15 <= (now-updated).total_seconds() <= max_age:
                continue
            try:
                outcomes = market.get('outcomes', [])
                odds = {norm(o['name']):float(o['price']) for o in outcomes}
                if len(outcomes) != 3 or set(odds) != expected or not all(math.isfinite(v) and v > 1 for v in odds.values()):
                    continue
                raw = {k:1/v for k,v in odds.items()}
                total = sum(raw.values())
                if not .98 <= total <= 1.25:
                    continue
                books[book['key']] = {k:v/total for k,v in raw.items()}
            except (KeyError, TypeError, ValueError):
                continue
    if len(books) < 3:
        return None
    if any(max(v[k] for v in books.values())-min(v[k] for v in books.values()) > .08 for k in expected):
        return None
    median = {k:statistics.median(v[k] for v in books.values()) for k in expected}
    total = sum(median.values())
    return {k:v/total for k,v in median.items()}, len(books)


def quota_status(usage, now):
    if not isinstance(usage.get('x-requests-used'), int) or not isinstance(usage.get('x-requests-remaining'), int):
        return 'usage headers missing; paid-credit requests blocked'
    if usage['x-requests-remaining'] <= 0:
        return 'provider quota exhausted'
    if credit_budget(usage, now) <= 0:
        return 'paced monthly allowance reached'
    return 'available'


def fetch_quotes(rows):
    """Bounded parallel public BBO checks: avoid aging live book prices serially."""
    def fetch(row):
        m, _, _, _ = row
        try:
            blob = request_json(requests.get, API + '/markets/' + quote(m['slug'], safe='') + '/bbo', 'Polymarket US')
            return row, blob.get('marketData') or {}, datetime.now(timezone.utc), None
        except ScannerError as exc:
            return row, {}, datetime.now(timezone.utc), str(exc)
    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(fetch, rows))


def run(now):
    all_markets = discover(now)
    diagnostics = {}
    usage = {}
    catalog = request_json(requests.get, 'https://api.the-odds-api.com/v4/sports', 'Odds API',
                           params={'apiKey': required_env('ODDS_API_KEY')}, usage=usage)
    if not isinstance(catalog, list):
        raise ScannerError('Unexpected sports catalog response')
    mapping = league_mapping(catalog)
    scoped = [(m, *classify_market(m, mapping)) for m in all_markets]
    scoped = [(m,g,k) for m,g,k in scoped if g]
    markets = [m for m,g,k in scoped]
    groups_by_id = {str(m['id']):g for m,g,k in scoped}
    keys_by_id = {str(m['id']):k for m,g,k in scoped}
    active_keys = {i['key'] for i in catalog if i.get('active')}
    state_path = Path('sports_state.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {'alerts': {}}
    cursor = state.get('soccer_cursor', 0)
    if type(cursor) is not int or cursor < 0:
        raise ScannerError('Invalid soccer rotation cursor')
    chosen, next_cursor = choose_leagues(scoped, active_keys, now, cursor)
    spread_reference = None
    spread_catalog_warning = None
    cap = min(3, credit_budget(usage, now))
    chosen = chosen[:cap]
    spread_candidates = []
    # Reserve existing league coverage first; expand moneyline-only discovery with
    # one basketball spread feed only when today's 3-credit cap has room.
    if len(chosen) < cap and any(k in chosen for k in ('basketball_ncaab','basketball_nba')):
        try:
            spread_candidates = [(m,*classify_market(m,mapping)) for m in discover(now,'spreads')]
            spread_candidates = [(m,g,k) for m,g,k in spread_candidates
                                 if k in chosen and g in (NBA,COLLEGE)
                                 and m.get('sportsMarketType') == 'basketball_team_full_game_spread']
            if spread_candidates:
                spread_reference = max((k for k in chosen if k in ('basketball_ncaab','basketball_nba')),
                                       key=lambda k: sum(x[2] == k for x in spread_candidates))
        except ScannerError:
            spread_catalog_warning = 'Basketball spread catalog unavailable; moneyline scan continued.'
    initial_quota = quota_status(usage, now)
    print(f'Sports quota at start: {initial_quota}; used={usage.get("x-requests-used", "unknown")}; remaining={usage.get("x-requests-remaining", "unknown")}; planned={chosen}; spread={spread_reference or "none"}')
    events_by_key = {}
    requested = 0
    for sport in chosen:
        budget = credit_budget(usage, now)
        if budget < 1 or requested >= cap:
            break
        include_spread = sport == spread_reference and budget >= 2 and requested + 2 <= cap
        rows = request_json(requests.get, 'https://api.the-odds-api.com/v4/sports/' + sport + '/odds',
                            'Odds API', params={'apiKey': required_env('ODDS_API_KEY'), 'regions': 'us',
                                                'markets': 'h2h,spreads' if include_spread else 'h2h',
                                                'oddsFormat': 'decimal'}, usage=usage)
        requested += 2 if include_spread else 1  # reserve worst case even when provider charges less
        if not isinstance(rows, list):
            raise ScannerError('Unexpected Odds API response')
        events_by_key[sport] = rows
        if include_spread:
            for m,g,k in spread_candidates:
                if k == sport:
                    scoped.append((m,g,k))
                    markets.append(m)
                    groups_by_id[str(m['id'])] = g
                    keys_by_id[str(m['id'])] = k
    if not any(soccer_key(k) for k in events_by_key):
        next_cursor = cursor
    targets, matched, errors = [], 0, []
    live_markets = 0
    pending = []
    soccer_research = []
    group_stats = {g:{'feed not fetched':0,'no exact fixture':0,'matched':0,'consensus or quote rejected':0,'assessed':0} for g in GROUPS}
    for m in markets:
        group = groups_by_id[str(m['id'])]
        key = keys_by_id[str(m['id'])]
        stats = group_stats[group]
        if key not in events_by_key:
            stats['feed not fetched'] += 1
            continue
        if group == SOCCER:
            # Never compare a 3-way result with a binary contract without verified settlement rules.
            e = match(m, events_by_key.get(key, []))
            if e:
                stats['matched'] += 1
                fair = soccer_consensus(e, max(now, datetime.now(timezone.utc)))
                if fair:
                    soccer_research.append((m, e, fair))
                    stats['assessed'] += 1
                else:
                    stats['consensus or quote rejected'] += 1
            else:
                stats['no exact fixture'] += 1
            continue
        e = match(m, events_by_key.get(key, []))
        if not e:
            stats['no exact fixture'] += 1
            continue
        stats['matched'] += 1
        matched += 1
        live = stamp(e['commence_time']) <= now
        live_markets += int(live)
        checked = max(now, datetime.now(timezone.utc))
        if m.get('marketType') == 'spreads' and not spread_consensus(m,e,checked):
            stats['consensus or quote rejected'] += 1
            diagnostics['unverified exact spread'] = diagnostics.get('unverified exact spread',0)+1
            continue
        pending.append((m,e,group,live))

    for (m,e,group,live), bbo, observed, error in fetch_quotes(pending):
        stats = group_stats[group]
        if error:
            errors.append(error)
            stats['consensus or quote rejected'] += 1
            continue
        checked = max(now, observed, datetime.now(timezone.utc))
        assessed = evaluate(m, bbo, e, checked, min_edge=-1, diagnostics=diagnostics)
        if not assessed:
            stats['consensus or quote rejected'] += 1
            continue
        stats['assessed'] += 1
        # One direction per game. Never pad the report with both opposing teams.
        p = max(assessed, key=lambda p: p['edge'])
        p['league'] = str((m['marketSides'][0].get('team') or {}).get('league', '')).upper()
        p['live'] = live
        p['group'] = group
        p['checked'] = checked.isoformat()
        p['fixture_id'] = (norm(e['home_team']), norm(e['away_team']), e['commence_time'])
        p['fixture'] = (m,e,group,live)
        targets.append(p)
    targets.sort(key=lambda p: p['edge'], reverse=True)
    # Refresh the actual BUY shortlist just before delivery. A side that drops
    # below the same threshold does not survive as a recommendation.
    shortlist = {}
    for p in targets:
        if p['edge'] >= .02 and p['group'] != NFL:
            shortlist.setdefault(p['fixture_id'],p)
    confirmed = []
    reviewed = set()
    for (m,e,g,_), bbo, observed, error in fetch_quotes([p['fixture'] for p in list(shortlist.values())[:10]]):
        fixture_id = (norm(e['home_team']), norm(e['away_team']), e['commence_time'])
        original = shortlist[fixture_id]
        reviewed.add(original['id'])
        t = max(now, observed, datetime.now(timezone.utc))
        current = evaluate(m,bbo,e,t,min_edge=.02) if not error else []
        candidate = next((p for p in current if p['id'] == original['id']),None)
        if candidate:
            confirmed.append(original | candidate | {'checked':t.isoformat()})
    confirmed.sort(key=lambda p:p['edge'], reverse=True)
    if targets:
        best = targets[0]
        print(f"Sports best initial net edge={best['edge']*100:+.2f} cents; "
              f"short of BUY cutoff by {max(0, .02-best['edge'])*100:.2f} cents")
    else:
        print('Sports: no book-verified, quote-valid candidate available for evaluation')
    # Eligible lines first. Watch items are limited and fenced off from BUYs.
    watch = []
    shown_fixtures = {p['fixture_id'] for p in confirmed}
    for p in targets:
        if p['id'] in reviewed or p['edge'] >= .02 or p['fixture_id'] in shown_fixtures or p['group'] == NFL:
            continue
        if p['cost'] - p['limit'] > .08 or p['limit'] < .10:
            continue
        watch.append(p)
        shown_fixtures.add(p['fixture_id'])
        if len(watch) >= 3:
            break
    selected = confirmed + watch
    basketball_count = sum(p['group'] in (COLLEGE,NBA) for p in targets)
    nfl_count = sum(p['group'] == NFL for p in targets)
    status = f'{len(confirmed)} BUY' if confirmed else 'NO BUY'
    lines = [f'SPORTS SCAN | {status} | ' + now.astimezone(ZoneInfo('America/Los_Angeles')).strftime('%-I:%M %p PT'),
             f'{basketball_count} assessed basketball / {nfl_count} NFL / {len(soccer_research)} soccer references.',
             'Model estimates, not guaranteed outcomes. No wagers placed.',
             f'Odds API: up to {requested} credits this run; {usage.get("x-requests-remaining", "unknown")} provider credits left; '
             f'{credit_budget(usage, now)} available under paced budget.']
    lines.append('Reference leagues: ' + (', '.join(events_by_key) or 'none'))
    lines.append('Extra spread sample: ' + (spread_reference if any(x.get('marketType')=='spreads' for x in markets) else 'not scanned this run'))
    lines.append('Quota status: ' + quota_status(usage, now))
    if spread_catalog_warning:
        lines.append(spread_catalog_warning)
    print('Sports reference feed event counts: ' + json.dumps({k:len(v) for k,v in events_by_key.items()}))
    print('Sports final quota: ' + quota_status(usage, now))
    coverage_lines = ['COVERAGE | counts are contracts, not distinct games.']
    for group in GROUPS:
        group_rows = [(m,k) for m,g,k in scoped if g == group]
        group_keys = sorted({k for m,k in group_rows if k})
        fetched = [k for k in group_keys if k in events_by_key]
        coverage_lines.append(f'{group}: {len(group_rows)} markets; {len(fetched)}/{len(group_keys)} mapped league feeds checked.')
        stats = group_stats[group]
        summary = '; '.join(f'{k}={v}' for k,v in stats.items())
        coverage_lines.append('Verification: ' + summary)
        print(f'Sports {group}: {summary}')
        if group == COLLEGE:
            coverage_lines.append('Lower divisions/NAIA/JUCO: exchange discovery only where identifiable; reference coverage not guaranteed.')
        if group == SOCCER:
            coverage_lines.append('Men’s soccer league keys discovered: ' + (', '.join(group_keys) or 'none'))
    if len(all_markets) > sum(m.get('marketType','moneyline') == 'moneyline' for m in markets):
        coverage_lines.append('Other or unclassified moneyline contracts were excluded.')
    def show(p, label):
        when = 'LIVE' if p['live'] else stamp(p['start']).astimezone(
            ZoneInfo('America/Los_Angeles')).strftime('%a %-I:%M%p PT')
        return (f"{label} | {format_side(p)} | {p['league']} {when}\n"
                f"Model {p['fair']:.0%} | Ask {p['cost']*100:.1f}¢ | "
                f"Max {p['limit']*100:.1f}¢ before fees if reverified | Edge {p['edge']*100:+.1f}¢ after costs | {p['books']} books\n"
                f"https://polymarket.us/market/{p['slug']}")
    if confirmed:
        lines.append('\nVERIFIED BUY — recheck ask before acting')
        lines.extend(show(p,'BUY') for p in confirmed)
    else:
        lines.append('No line passed the rechecked 2¢ net threshold after fees and buffer.')
    if watch:
        lines.append('\nWATCH ONLY — these are not buys; wait for price and re-scan.')
        lines.extend(show(p,'PASS') for p in watch)
    if nfl_count:
        lines.append('NFL: two-way reference excludes ties; no BUY without settlement equivalence.')
    lines.append('\n' + SOCCER + ' | regulation 1X2 research only')
    soccer_research.sort(key=lambda item:abs((stamp(item[1]['commence_time'])-now).total_seconds()))
    if not soccer_research:
        lines.append('No exact fixture with three fresh reference books; no verified soccer comparison.')
    for m,e,(fair,books) in soccer_research[:5]:
        lines.append(f"{e['home_team']} vs {e['away_team']} | {books} books | "
                     f"Home {fair[norm(e['home_team'])]:.0%} / Draw {fair['draw']:.0%} / Away {fair[norm(e['away_team'])]:.0%} "
                     f"| No exchange edge calculated | https://polymarket.us/market/{m['slug']}")
    lines.append('')
    lines.extend(coverage_lines)
    # Raw game listings are not verified research. Omit them from Telegram.
    lines.append(f'{len(confirmed)} qualified entries; no forced picks.')
    if errors:
        lines.append(f'Warning: {len(errors)} quote requests failed.')
    if not selected:
        lines.append(f'No verified basketball or NFL comparisons. {matched} matched; {len(markets)} scoped contracts discovered.')
        if not events_by_key:
            lines.append('No independent odds retrieved: ' + quota_status(usage, now) + '.')
    if diagnostics:
        lines.append('Two-way moneyline rejection reasons: ' + '; '.join(f'{k}={v}' for k,v in sorted(diagnostics.items())))
        print('Sports rejection reasons: ' + json.dumps(diagnostics))
    lines.append('Estimates only. Check price before acting. No bets placed.')
    body = '\n'.join(lines)
    print(f'Sports: discovered={len(markets)} matched={matched} live={live_markets} qualifying={len(confirmed)} reported={len(selected)} errors={len(errors)}')
    def delivered():
        state['soccer_cursor'] = next_cursor
        for p in selected:
            state['alerts'][p['id']] = {'cost': p['cost'], 'time': now.isoformat()}
        state['alerts'] = {k:v for k,v in state['alerts'].items() if stamp(v['time']) and now - stamp(v['time']) < timedelta(days=3)}
        state_path.write_text(json.dumps(state, indent=2) + '\n')
    return body, delivered
