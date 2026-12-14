import { CircleAlert } from 'lucide-react'
import { Badge, Empty, Evidence, ProductDetails, Source } from './components'
import { AccountTags } from './account-tags'
import { GoogleLoginBadge } from './google-verification'
import { BROWSERS, PRODUCTS, RUN_STATUS, accountEmail, country, time, tone } from './model'
import type { Account, Run } from './model'

export function RunSummary({ run, showLinks = true }: { run: Run | null; showLinks?: boolean }) {
  if (!run) return <Badge>尚未检测</Badge>
  const [label, color] = RUN_STATUS[run.status] ?? ['待核验', 'gray']
  return <div className="run-summary">
    <Badge tone={color}>{label}</Badge>
    {run.reason && <small>{run.reason}</small>}
    {run.indicators?.map((item, index) => <div className="reason" key={index}><span className={'reason-text ' + tone(item.level)}><CircleAlert size={13} />{item.label}</span>{showLinks && <Source url={item.source_url}>证据</Source>}</div>)}
  </div>
}

function Detection({ run }: { run: Run }) {
  const { search, terms, proxy } = run
  return <>
    <div className="detail-grid">
      <article className="detail-card"><h3>Google 我的位置</h3>
        <strong>{search?.estimated_location || (search?.estimated_country ? country(search.estimated_country) : '未读取到位置')}</strong>
        {search?.estimated_country === 'CN' && <Badge tone="red">中国大陆估算位置</Badge>}
        <dl><dt>国家/地区</dt><dd>{country(search?.estimated_country)}</dd><dt>定位依据原文</dt><dd>{search?.source_label_original ?? '—'}</dd><dt>中文解释</dt><dd>{search?.source_label_chinese ?? '—'}</dd><dt>采集时间</dt><dd>{time(search?.checked_at)}</dd></dl>
        <Source url={search?.evidence_url}>Google 我的位置来源</Source>
        <Evidence key={search?.screenshot_path ?? ''} path={search?.screenshot_path} label="Google 我的位置证据" />
      </article>
      <article className="detail-card"><h3>Google 服务条款国家/地区版本（账号关联地区）</h3>
        <strong>{terms?.signed_in_verified ? terms.terms_country_chinese ?? terms.terms_country_original ?? '无法读取国家/地区' : '未验证账号关联地区'}</strong>
        {terms?.signed_in_verified && terms.terms_country_code === 'CN' && <Badge tone="red">中国大陆</Badge>}
        <dl><dt>国家/地区原文</dt><dd>{terms?.signed_in_verified ? terms.terms_country_original ?? '—' : '—'}</dd><dt>条款生效日期</dt><dd>{terms?.terms_effective_date ?? '—'}</dd><dt>采集时间</dt><dd>{time(terms?.checked_at)}</dd></dl>
        <Source url={terms?.terms_url}>Google 服务条款</Source>
        <Evidence key={terms?.screenshot_path ?? ''} path={terms?.screenshot_path} label="Google 服务条款国家/地区版本证据" />
      </article>
    </div>
    {proxy && <article className="detail-card"><h3>代理与出口核验</h3>
      <dl><dt>国家/地区</dt><dd>{country(proxy.exit_country)}</dd><dt>出口 IP</dt><dd>{proxy.exit_ip ?? '—'}</dd>
      {(['dns_ok', 'tcp_ok', 'http_ok'] as const).map((key, index) => <div className="contents" key={key}><dt>{['DNS', 'TCP', 'HTTP'][index]}</dt><dd>{proxy[key] == null ? '—' : proxy[key] ? '通过' : '失败'}</dd></div>)}
      <dt>采集时间</dt><dd>{time(proxy.checked_at ?? run.completed_at)}</dd></dl>
      {proxy.reason && <p className="muted">{proxy.reason}</p>}<Source url={proxy.source_url ?? proxy.evidence_url}>出口检测来源</Source>
    </article>}
  </>
}

export function AccountDetails({ account, history }: { account: Account; history: Run[] }) {
  return <div className="detail-stack">
    <dl className="detail-meta"><dt>账号</dt><dd>{accountEmail(account)}</dd><dt>序号</dt><dd>{account.sequence ?? account.id}</dd><dt>环境名称</dt><dd>
      <strong>{account.environment_name || (account.browser_kind ? '未命名环境' : '未绑定')}</strong>
      {account.browser_kind && <div className="muted">{BROWSERS[account.browser_kind]}{account.browser_profile_id ? ' · ' + account.browser_profile_id : ''}</div>}
    </dd><dt>代理</dt><dd>{account.proxy?.name ?? '未绑定'}</dd><dt>登录核验</dt><dd><GoogleLoginBadge account={account} /></dd>{account.tags?.length ? <><dt>标签</dt><dd><AccountTags tags={account.tags} /></dd></> : null}{account.notes && <><dt>备注</dt><dd>{account.notes}</dd></>}</dl>
    {account.latest ? <><RunSummary run={account.latest} /><Detection run={account.latest} /></> : <Empty>完成一次核验后可查看地区和证据。</Empty>}
    <section><h3>当前产品支持</h3><div className="product-grid">{PRODUCTS.map(product => {
      const result = (account.products ?? account.latest?.products ?? []).find(value => value.product_id === product.id)
      return <article className="detail-card" key={product.id}><strong>{product.name}</strong>{result ? <ProductDetails product={result} /> : <Badge>待核验</Badge>}</article>
    })}</div></section>
    <section><h3>历史记录</h3>{history.length === 0 ? <Empty>暂无历史记录。</Empty> : <ol className="timeline">
      {history.map((run, index) => {
        const previous = history[index + 1]
        const changes = [
          previous?.search?.estimated_location !== run.search?.estimated_location ? 'Google 我的位置' : '',
          previous?.search?.source_label_original !== run.search?.source_label_original ? '定位依据' : '',
          previous?.terms?.terms_country_code !== run.terms?.terms_country_code ? '条款地区' : '',
          PRODUCTS.some(product => previous?.products?.find(value => value.product_id === product.id)?.status !== run.products?.find(value => value.product_id === product.id)?.status) ? '产品支持' : '',
        ].filter(Boolean)
        return <li key={run.id}><details><summary><strong>{time(run.completed_at ?? run.started_at)}</strong><span>{run.search?.estimated_location ?? '无估算地点'}</span><span>{run.terms?.signed_in_verified ? country(run.terms.terms_country_code) : '账号未核实'}</span>{previous && changes.length > 0 && <Badge tone="yellow">{changes.join('、')}变化</Badge>}</summary>
          <div className="detail-stack"><RunSummary run={run} /><Detection run={run} /><div className="product-grid">{run.products?.map(product => <article className="detail-card" key={product.product_id}><strong>{PRODUCTS.find(item => item.id === product.product_id)?.name ?? product.product_id}</strong><ProductDetails product={product} /></article>)}</div></div>
        </details></li>
      })}
    </ol>}</section>
  </div>
}
