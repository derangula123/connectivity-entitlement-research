import React from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AppLayout } from './layouts/AppLayout';
import { OverviewPage } from './pages/OverviewPage';
import { MechanismCentralizedPage } from './pages/MechanismCentralizedPage';
import { MechanismPartitionPage } from './pages/MechanismPartitionPage';
import { MechanismTokenPage } from './pages/MechanismTokenPage';
import { ExperimentRunnerPage } from './pages/ExperimentRunnerPage';
import { ResultsComparisonPage } from './pages/ResultsComparisonPage';
import { EventLogsPage } from './pages/EventLogsPage';

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<AppLayout />}>
          <Route index element={<OverviewPage />} />
          <Route path="mechanism-1" element={<MechanismCentralizedPage />} />
          <Route path="mechanism-2" element={<MechanismPartitionPage />} />
          <Route path="mechanism-3" element={<MechanismTokenPage />} />
          <Route path="experiments" element={<ExperimentRunnerPage />} />
          <Route path="results" element={<ResultsComparisonPage />} />
          <Route path="events" element={<EventLogsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}

export default App;
