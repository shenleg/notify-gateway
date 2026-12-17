// 配置工作台的展示部件：区块标题、实例清单行与同级视图切换。
import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

/** 显示左对齐的区块标题，可附加说明、图标与右侧操作；id 可用于标记所属区域。 */
export function PanelHeading({ title, icon: Icon, id, description, actions }: {
  title: string; icon?: LucideIcon; id?: string; description?: ReactNode; actions?: ReactNode;
}) {
  return <div className="panel-heading">
    <div className="panel-heading-title">
      {Icon && <span className="panel-heading-icon"><Icon aria-hidden="true" /></span>}
      <div><h2 id={id}>{title}</h2>{description && <p>{description}</p>}</div>
    </div>
    {actions && <div className="panel-heading-actions">{actions}</div>}
  </div>;
}

/** 显示实例的名称、状态、次要信息和操作；label 标记可导航的独立条目。 */
export function CatalogRow({ title, icon: Icon, status, description, actions, label, children }: {
  title: string; icon: LucideIcon; status?: ReactNode; description?: ReactNode; actions?: ReactNode;
  label?: string; children?: ReactNode;
}) {
  return <article aria-label={label} className="catalog-row">
    <div className="catalog-header">
      <span className="catalog-icon"><Icon aria-hidden="true" /></span>
      <div className="catalog-identity">
        <div className="catalog-name"><h3>{title}</h3>{status}</div>
        {description && <div className="catalog-description">{description}</div>}
      </div>
      {actions && <div className="catalog-actions">{actions}</div>}
    </div>
    {children && <div className="catalog-body">{children}</div>}
  </article>;
}

type Choice<T> = { value: T; label: string; icon?: LucideIcon };

/** 显示一组互斥视图按钮；onChange 接收选项的 value，当前项通过 aria-pressed 标记。 */
export function ChoiceBar<T extends string | number>({ label, choices, value, onChange, vertical = false }: {
  label: string; choices: readonly Choice<T>[]; value: T; onChange: (value: T) => void; vertical?: boolean;
}) {
  return <div className={`workspace-choices${vertical ? ' is-vertical' : ''}`} role="group" aria-label={label}>
    {choices.map(({ value: key, label: title, icon: Icon }) => <button key={key} type="button" className="plain"
      aria-pressed={key === value} onClick={() => onChange(key)}>{Icon && <Icon aria-hidden="true" />}{title}</button>)}
  </div>;
}
