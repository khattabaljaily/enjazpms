import re, sys
FIX = 'مُصلحة'
PMS = {**{k: '6e8efbe' for k in '01 02 03 04 06 07 09 14 17 20 21 22 23 24 26 27 29 30'.split()},
       '08': '5d25a0a', '10': '5d25a0a', '11': '5d25a0a', '12': '394015e', '28': '24aa974', '18': '24aa974',
       '32': 'ee98fff', '33': 'bc4ba76', '19': 'b1975ae', '36': '6fbaae7', '37': '6fbaae7', '34': 'cf85b48',
       '35': 'c6e3d72', '16': '3078569', '13': '0ef00f4', '40': '48ffa52', '42': '48ffa52', '25': 'a1bc3b6',
       '31': '0c61635', '44': '1cc6928', '43': '4084df1', '41': '0379e8e', '38': 'a8a886c', '39': '0f2c68e',
       '05': '400ee41'}
IMS = {**{k: 'bed0450' for k in '01 02 03 04 06 07 09 14 15 18 21 22 23 24 25 27 29 30'.split()},
       '08': '46dc9d9', '10': '46dc9d9', '11': '46dc9d9', '12': '27a19d3', '28': 'aee2f78', '19': 'aee2f78',
       '33': 'bf11365', '35': '627a22e', '20': '3a83633', '38': '53cd310', '39': '53cd310', '36': '38c77bd',
       '37': '449ea56', '16': 'c52b1cf', '17': 'c52b1cf', '34': 'c52b1cf', '13': '6698518', '42': '09e0536',
       '44': '09e0536', '26': '86ff400', '32': 'ca60fa0', '46': '8982d90', '45': 'bdfaccd', '40': '2492862',
       '41': 'a3783c4', '05': '3046c21'}
NOTES = {('pms', '39'): ' (النص الصغير وأهداف اللمس؛ التباين يُقاس في مسح الجولة الثالثة)',
         ('ims', '41'): ' (النص الصغير وأهداف اللمس؛ التباين يُقاس في مسح الجولة الثالثة)'}
OPEN = {('ims', '31'): 'مفتوحة — قرار للمالك (انظر القرارات)'}
path, proj = sys.argv[1], sys.argv[2]
m = PMS if proj == 'pms' else IMS
out = []
for line in open(path, encoding='utf-8').read().split('\n'):
    mm = re.match(r'^\| KT-(\d\d) \|', line)
    if mm and line.rstrip().endswith('|'):
        kid = mm.group(1)
        cells = line.rstrip().rstrip('|').split('|')
        if (proj, kid) in OPEN:
            cells[-1] = ' ' + OPEN[(proj, kid)] + ' '
        elif kid in m:
            cells[-1] = f' {FIX} — `{m[kid]}`{NOTES.get((proj, kid), "")} '
        line = '|'.join(cells) + '|'
    out.append(line)
open(path, 'w', encoding='utf-8').write('\n'.join(out))
print('ok', path)
