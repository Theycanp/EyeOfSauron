import { ChevronRight, CircleAlert } from 'lucide-react'
import type { ConsoleProblem } from '../../shared/types'
import { hrefTo, localHref } from '../../shared/routes'
import { Link } from '../../shared/ui/Link'

/** What needs a decision or a hand; nothing at all while everything runs. */
export function ProblemList({ problems }: { problems: ConsoleProblem[] }) {
  if (!problems.length) return null
  return <ul className="problem-list" aria-label="需要处理">{problems.map((problem) => <li key={`${problem.kind}:${problem.text}`}>
    <Link href={localHref(problem.href, hrefTo('maintenance'))}><CircleAlert size={18} /><span>{problem.text}</span><ChevronRight size={17} /></Link>
  </li>)}</ul>
}
