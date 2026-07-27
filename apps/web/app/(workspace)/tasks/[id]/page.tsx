import { TaskDetailView } from '../../../../features/tasks/TaskDetailView';

export default function TaskDetailPage({ params }: { params: { id: string } }) {
  return <TaskDetailView taskId={params.id} />;
}
