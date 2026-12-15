// 在后台同源浏览发行资料，下载与文档绑定的开发包。
import { useEffect, useState } from 'react';
import { api } from '../../shared/api/api';
import { Loading } from '../../shared/ui/controls';

type Release = { image_version: string; api_version: number; sha256: string;
  documents: { title: string; text: string }[] };

/** 返回当前发行版的文档和下载入口；无需参数，请求失败时在页面显示错误。 */
export function Development() {
  const [release, setRelease] = useState<Release>();
  const [current, setCurrent] = useState(0);
  const [error, setError] = useState('');
  useEffect(() => {
    api<Release>('admin/development').then(setRelease).catch(err => setError(err.message));
  }, []);
  if (error) return <p role="alert">{error}</p>;
  if (!release) return <Loading>正在加载开发指南…</Loading>;
  return <>
    <section>
      <a href="/api/admin/development/package" download>下载开发包</a>
      <dl className="development-version">
        <dt>镜像发行指纹</dt><dd><code>{release.image_version}</code></dd>
        <dt>Adapter 接口版本</dt><dd>{release.api_version}</dd>
        <dt>开发包 SHA-256</dt><dd><code>{release.sha256}</code></dd>
      </dl>
    </section>
    <section>
      <div className="log-toolbar"><div role="group" aria-label="发行文档">
        {release.documents.map(({ title }, index) => <button key={title}
          aria-pressed={current === index} onClick={() => setCurrent(index)}>{title}</button>)}
      </div></div>
      <pre className="development-document">{release.documents[current].text}</pre>
    </section>
  </>;
}
