#!/usr/bin/env python3
"""
Carteira da Berkshire Hathaway para a Sala Buffett do G20 Hub (dez/2026).

Lê os formulários 13F que a Berkshire entrega à SEC todo trimestre (ações americanas que ela
tem na bolsa, com 45 dias de atraso) e grava em dados/berkshire/:
  13f.json   { atualizado, cik, emp: { cusip: [nome, ticker, classe] },
               tri: [ { p: '2026-09-30', e: '2026-11-14', url, total, pos: [[cusip, valor_usd, acoes], ...] }, ... ] }
             (tri do mais novo para o mais antigo; valores em dólares; desde 2013, quando o 13F virou XML)
  cusip.json cache CUSIP -> ticker (OpenFIGI), para não perguntar de novo a cada rodada.

Fontes gratuitas, sem chave:
  SEC EDGAR (data.sec.gov / www.sec.gov): lista de entregas e a tabela de posições (information table).
  OpenFIGI (api.openfigi.com): converte CUSIP em ticker.
Emendas (13F-HR/A): "RESTATEMENT" substitui o trimestre; "NEW HOLDINGS" acrescenta posições que a
Berkshire tinha pedido para manter em sigilo (foi assim com a Chubb, revelada em maio de 2024).
Até 2022 a SEC pedia os valores em milhares de dólares; desde 03/01/2023, em dólares.
Fica de fora do 13F: caixa, títulos do Tesouro, as empresas controladas (BNSF, GEICO...) e as ações
fora dos EUA (como as cinco tradings japonesas).
Roda pela tarefa .github/workflows/berkshire-13f.yml. Só biblioteca padrão do Python.
"""
import json, os, re, sys, time, urllib.request, xml.etree.ElementTree as ET

CIK = 1067983
UA = {'User-Agent': 'G20 Hub contato@g20hub.com', 'Accept-Encoding': 'identity'}   # a SEC exige identificação
RAIZ = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SAIDA = os.path.join(RAIZ, 'dados', 'berkshire')
DESDE = '2013-06-30'
# Ajustes manuais: CUSIP -> ticker quando o OpenFIGI não resolve ou devolve a classe errada
FIXO = {   # dez/2026: empresas que o OpenFIGI não resolve (fora da bolsa americana hoje, sede fora dos EUA ou classes especiais)
    '00507V109': 'ATVI', 'G0176J109': 'ALLE', 'G0403H108': 'AON', 'G0750C108': 'AXTA', '067901108': 'GOLD',
    '16117M305': 'CHTR', '167250109': 'CBI', 'H1467J104': 'CB', '25490A309': 'DTV', '25470M109': 'DISH',
    '30219G108': 'ESRX', '30231G102': 'XOM', '369604103': 'GE', '37733W105': 'GSK', '50076Q106': 'KRFT',
    '523768109': 'LEE', 'G5480U104': 'LBTYA', 'G5480U120': 'LBTYK', 'G5480U138': 'LILA', 'G5480U153': 'LILAK',
    'G9001E102': 'LILA', 'G9001E128': 'LILAK', '531229854': 'FWONK', '531229722': 'LLYVK', '531229748': 'LLYVA',
    '531229789': 'LSXMK', '531229813': 'LSXMA', '531229102': 'LMCA', '531229300': 'LMCK', '531229409': 'LSXMA',
    '531229607': 'LSXMK', '531229870': 'FWONA', '584404107': 'MEG', '58441K100': 'MEG', '61166W101': 'MON',
    '637071101': 'NOV', 'G6693N103': 'NU', 'G6683N103': 'NU', '92556H206': 'PARA', '740189105': 'PCP',
    '756577102': 'RHT', 'G7709Q104': 'RPRX', '82968B103': 'SIRI', '85571Q102': 'STRZA', 'G85158106': 'STNE',
    '862121100': 'STOR', '881624209': 'TEVA', '891027104': 'TMK', '90130A101': 'FOXA', '903293405': 'USG',
    '92553P201': 'VIAB', '92927K102': 'WBC', '939640108': 'WPO',
}


def pedir(url, dados=None, cab=None, tentativas=4):
    for i in range(tentativas):
        try:
            req = urllib.request.Request(url, data=dados, headers=cab or UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                corpo = r.read()
            time.sleep(0.15)   # a SEC aceita até 10 pedidos por segundo
            return corpo
        except Exception as e:   # noqa: BLE001
            if i == tentativas - 1:
                raise
            print('  tentando de novo:', url, e)
            time.sleep(3 * (i + 1))


def jpedir(url):
    return json.loads(pedir(url).decode('utf-8'))


def entregas():
    """Todas as entregas 13F-HR e 13F-HR/A da Berkshire, com data, período e número de protocolo."""
    base = jpedir('https://data.sec.gov/submissions/CIK%010d.json' % CIK)
    blocos = [base['filings']['recent']]
    for f in base['filings'].get('files', []):
        blocos.append(jpedir('https://data.sec.gov/submissions/' + f['name']))
    out = []
    for b in blocos:
        for i, form in enumerate(b['form']):
            if form in ('13F-HR', '13F-HR/A'):
                out.append({'form': form, 'acc': b['accessionNumber'][i], 'data': b['filingDate'][i],
                            'p': b.get('reportDate', [''] * len(b['form']))[i]})
    return out


def sem_ns(tag):
    return tag.split('}', 1)[-1]


def achar(no, nome):
    for f in no.iter():
        if sem_ns(f.tag) == nome:
            return (f.text or '').strip()
    return ''


def ler_entrega(e):
    """Abre a pasta da entrega, acha a tabela de posições e o tipo de emenda."""
    pasta = 'https://www.sec.gov/Archives/edgar/data/%d/%s/' % (CIK, e['acc'].replace('-', ''))
    itens = [x['name'] for x in jpedir(pasta + 'index.json')['directory']['item']]
    xmls = [n for n in itens if n.lower().endswith('.xml')]
    prim = next((n for n in xmls if n.lower() == 'primary_doc.xml'), None)
    tipo, periodo = '', e['p']
    if prim:
        raiz = ET.fromstring(pedir(pasta + prim))
        tipo = achar(raiz, 'amendmentType').upper()
        p = achar(raiz, 'periodOfReport')   # MM-DD-AAAA
        if re.match(r'\d\d-\d\d-\d{4}$', p):
            periodo = p[6:] + '-' + p[:2] + '-' + p[3:5]
    tabela = next((n for n in xmls if n != prim), None)
    pos = {}
    if tabela:
        raiz = ET.fromstring(pedir(pasta + tabela))
        mil = e['data'] < '2023-01-03'
        for it in raiz:
            if sem_ns(it.tag) != 'infoTable':
                continue
            if achar(it, 'putCall'):
                continue   # opções não entram
            if achar(it, 'sshPrnamtType').upper() not in ('SH', ''):
                continue   # só ações (não títulos de dívida)
            cusip = achar(it, 'cusip').upper()
            valor = float(achar(it, 'value') or 0) * (1000 if mil else 1)
            acoes = float(achar(it, 'sshPrnamt') or 0)
            a = pos.setdefault(cusip, {'nome': achar(it, 'nameOfIssuer'), 'classe': achar(it, 'titleOfClass'), 'v': 0.0, 'q': 0.0})
            a['v'] += valor   # a Berkshire informa a mesma ação em várias linhas (uma por gestor)
            a['q'] += acoes
    return {'p': periodo, 'e': e['data'], 'tipo': tipo, 'form': e['form'], 'url': pasta, 'pos': pos}


def tickers(cusips, cache):
    falta = [c for c in cusips if c not in cache and c not in FIXO]
    for i in range(0, len(falta), 10):
        lote = falta[i:i + 10]
        corpo = json.dumps([{'idType': 'ID_CUSIP', 'idValue': c, 'exchCode': 'US'} for c in lote]).encode()
        try:
            res = json.loads(pedir('https://api.openfigi.com/v3/mapping', corpo, {'Content-Type': 'application/json'}))
        except Exception as e:   # noqa: BLE001
            print('  OpenFIGI falhou neste lote:', e)
            continue
        for c, r in zip(lote, res):
            d = (r.get('data') or [{}])[0]
            if d.get('ticker'):
                cache[c] = d['ticker'].replace('/', '.')
        time.sleep(2.6)   # sem chave: até 25 pedidos por minuto
    return {c: FIXO.get(c, cache.get(c, '')) for c in cusips}


def main():
    os.makedirs(SAIDA, exist_ok=True)
    arq_cache = os.path.join(SAIDA, 'cusip.json')
    cache = json.load(open(arq_cache)) if os.path.exists(arq_cache) else {}
    lista = sorted(entregas(), key=lambda x: x['data'])
    print('Entregas 13F encontradas:', len(lista))
    tri = {}
    for e in lista:
        if e['p'] and e['p'] < DESDE:
            continue
        try:
            r = ler_entrega(e)
        except Exception as ex:   # noqa: BLE001
            print('  falhou', e['acc'], ex)
            continue
        if not r['p'] or r['p'] < DESDE or not r['pos']:
            continue
        atual = tri.get(r['p'])
        if r['form'] == '13F-HR' or r['tipo'] == 'RESTATEMENT' or not atual:
            tri[r['p']] = r
        else:   # NEW HOLDINGS: soma as posições reveladas depois
            for c, a in r['pos'].items():
                if c not in atual['pos']:
                    atual['pos'][c] = a
            atual['e2'] = r['e']
        print('  %s %s %s posições' % (r['p'], r['form'], len(r['pos'])))
    if not tri:
        print('::error::Nenhum 13F lido.')
        sys.exit(1)
    cusips = sorted({c for t in tri.values() for c in t['pos']})
    tk = tickers(cusips, cache)
    emp = {}
    for t in tri.values():
        for c, a in t['pos'].items():
            emp[c] = [a['nome'], tk.get(c, ''), a['classe']]
    saida = {'atualizado': time.strftime('%Y-%m-%d'), 'cik': CIK, 'emp': emp, 'tri': []}
    for p in sorted(tri, reverse=True):
        t = tri[p]
        pos = sorted(([c, round(a['v']), round(a['q'])] for c, a in t['pos'].items()), key=lambda x: -x[1])
        item = {'p': p, 'e': t['e'], 'url': t['url'], 'total': sum(x[1] for x in pos), 'pos': pos}
        if t.get('e2'):
            item['e2'] = t['e2']
        saida['tri'].append(item)
    novo = json.dumps(saida, ensure_ascii=False, separators=(',', ':'))
    arq = os.path.join(SAIDA, '13f.json')
    velho = open(arq).read() if os.path.exists(arq) else ''
    # não regrava só por causa da data de atualização
    if velho and json.loads(velho).get('tri') == saida['tri'] and json.loads(velho).get('emp') == emp:
        print('Nada mudou.')
    else:
        open(arq, 'w').write(novo)
        print('Gravado', arq, len(saida['tri']), 'trimestres,', len(emp), 'empresas')
    json.dump(cache, open(arq_cache, 'w'), ensure_ascii=False, indent=0, sort_keys=True)
    gravar_ultimo(saida)


def gravar_ultimo(saida):
    """dez/2026: resumo pequeno do trimestre mais recente (ultimo.json, ~2 KB), lido pelo sino e pelo
    Hubble do G20 Hub sem baixar o 13f.json inteiro. Desdobramento (2:1, 3:1...) não conta como compra."""
    tri, emp = saida['tri'], saida['emp']
    if not tri:
        return
    t, ant = tri[0], (tri[1] if len(tri) > 1 else None)
    ap = {x[0]: x for x in ant['pos']} if ant else {}
    def nome(c):
        e = emp.get(c, ['', '', ''])
        return [e[1] or '', e[0]]
    mov = {'novas': [], 'mais': [], 'menos': [], 'zerou': []}
    for c, v, q in t['pos']:
        if not ant:
            break
        a = ap.get(c)
        if not a:
            mov['novas'].append(nome(c) + [v])
            continue
        if not a[2]:
            continue
        r = q / a[2]
        if any(abs(r - n) < n * 0.001 for n in (2, 3, 4, 5, 10, 20)) or abs(r - 1) < 0.001:
            continue
        mov['mais' if r > 1 else 'menos'].append(nome(c) + [v, round((r - 1) * 100, 1)])
    if ant:
        atual = {x[0] for x in t['pos']}
        mov['zerou'] = [nome(c) + [v] for c, v, q in ant['pos'] if c not in atual]
    top = [nome(c) + [v, round(v / t['total'] * 100, 1) if t['total'] else 0] for c, v, q in t['pos'][:5]]
    u = {'p': t['p'], 'e': t['e'], 'e2': t.get('e2', ''), 'url': t['url'], 'total': t['total'], 'n': len(t['pos']),
         'ant': ant['p'] if ant else '', 'top': top, **mov}
    arq = os.path.join(SAIDA, 'ultimo.json')
    novo = json.dumps(u, ensure_ascii=False, separators=(',', ':'))
    if not os.path.exists(arq) or open(arq).read() != novo:
        open(arq, 'w').write(novo)
        print('Gravado', arq)


if __name__ == '__main__':
    main()
