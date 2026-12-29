// Only a manual run can authorize publication. A newer push invalidates that approval.
module.exports = async function checkCI({github, context, sha, docs = false, distributions = false}) {
  const responses = await Promise.all(['push', 'workflow_dispatch'].map(event =>
    github.rest.actions.listWorkflowRuns({
      ...context.repo, workflow_id: 'ci.yml', head_sha: sha,
      branch: 'master', event, per_page: 1,
    })));
  const run = responses.flatMap(({data}) => data.workflow_runs)
    .sort((left, right) => right.id - left.id)[0];
  if (!run || run.head_sha !== sha || run.head_branch !== 'master' ||
      run.event !== 'workflow_dispatch' ||
      run.head_repository?.full_name !== `${context.repo.owner}/${context.repo.repo}` ||
      run.status !== 'completed' || run.conclusion !== 'success') {
    throw new Error(`Commit ${sha} needs a successful manual master CI run as its latest validation. ` +
      'Run ci.yml manually on master at that exact commit and wait for it to pass before retrying publication.');
  }

  const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun, {
    ...context.repo, run_id: run.id, filter: 'latest', per_page: 100,
  });
  for (const name of ['CI ready', 'Release ready']) {
    if (!jobs.some(job => job.name === name &&
        job.status === 'completed' && job.conclusion === 'success')) {
      throw new Error(`CI run ${run.id} has no successful ${name} validation gate. ` +
        'Complete full CI on master at the exact release commit, then retry publication.');
    }
  }

  const requiredArtifacts = [
    ...(docs ? ['quite-admin-docs'] : []),
    ...(distributions ? ['quite-admin-distributions'] : []),
  ];
  if (requiredArtifacts.length) {
    const artifacts = await github.paginate(github.rest.actions.listWorkflowRunArtifacts, {
      ...context.repo, run_id: run.id, per_page: 100,
    });
    for (const name of requiredArtifacts) {
      if (!artifacts.some(artifact => artifact.name === name && !artifact.expired)) {
        throw new Error(`CI run ${run.id} has no available ${name} artifact. ` +
          'Rerun that CI to rebuild the release artifacts, then retry publication.');
      }
    }
  }
  return run.id;
};
